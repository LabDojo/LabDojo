"""Offline checks for the native verl SFT example and dataset preflight."""

from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from omegaconf import OmegaConf
import pyarrow as pa
import pyarrow.parquet as pq
from tokenizers import Tokenizer, decoders, models, pre_tokenizers
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer, GPT2Config, GPT2LMHeadModel, PreTrainedTokenizerFast
from verl.utils.dataset.dataset_utils import SFTTensorCollator
from verl.utils.dataset.multiturn_sft_dataset import MultiTurnSFTDataset
from verl.workers.utils.losses import sft_loss

from labdojo.train.adapters.sft import check_sft
from labdojo.train.demonstrations import DataPlan, generate
from labdojo.train.sft_data import prepare_sft


EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "verl" / "sft.sh"


def _tokenizer():
    alphabet = sorted(pre_tokenizers.ByteLevel.alphabet())
    engine = Tokenizer(models.BPE(vocab={char: i for i, char in enumerate(alphabet)}, merges=[]))
    engine.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    engine.decoder = decoders.ByteLevel()
    tokenizer = PreTrainedTokenizerFast(tokenizer_object=engine, eos_token="<eos>", pad_token="<pad>")
    tokenizer.chat_template = (
        "{% for m in messages %}{{m.role + '\\n' + m.content + eos_token + '\\n'}}{% endfor %}"
        "{% if add_generation_prompt %}{{'assistant\\n'}}{% endif %}"
    )
    return tokenizer


class SFTTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="labdojo sft, ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.model = self.root / "local chat model"
        self.out = self.root / "fresh output"
        self.source = self.root / "source"
        self.data = self.root / "data" / "train.parquet"
        self.pin = generate(self.source, DataPlan(4, 1), strategies=["total_time"])["manifest_sha256"]
        self.tokenizer = _tokenizer()
        self.tokenizer.save_pretrained(self.model)
        config = GPT2Config(
            vocab_size=len(self.tokenizer), n_positions=2048, n_layer=1, n_head=1, n_embd=16,
            bos_token_id=self.tokenizer.bos_token_id, eos_token_id=self.tokenizer.eos_token_id,
            pad_token_id=self.tokenizer.pad_token_id, use_cache=False,
            attn_pdrop=0.0, embd_pdrop=0.0, resid_pdrop=0.0,
        )
        with torch.random.fork_rng(devices=[]):
            torch.manual_seed(211)
            GPT2LMHeadModel(config).save_pretrained(self.model)
        prepare_sft(self.source, self.data.parent, self.pin)
        (self.data.parent / "validation.parquet").write_text("evaluation partition must stay unread", encoding="utf-8")
        self.rows = pq.ParquetFile(self.data).read().to_pylist()

    def write_rows(self, rows):
        pq.write_table(pa.Table.from_pylist(rows), self.data)

    def preflight(self, **kwargs):
        return check_sft(self.data, self.model, source=self.source, expected=self.pin, **kwargs)

    def script(self, *args, gpus="1", batch_size="4", max_length="2048"):
        return subprocess.run(
            ["bash", str(EXAMPLE), "--source", str(self.source), "--expected", self.pin,
             str(self.data.parent), str(self.model), str(self.out), *args],
            cwd=self.root,
            env={**os.environ, "LABDOJO_PYTHON": sys.executable, "CUDA_VISIBLE_DEVICES": "",
                 "GPUS": gpus, "BATCH_SIZE": batch_size, "MAX_LENGTH": max_length},
            capture_output=True, text=True, timeout=35,
        )

    def native_config(self, **kwargs):
        result = self.script(**kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('"samples": 4', result.stderr)
        self.assertFalse(self.out.exists())
        return OmegaConf.create(result.stdout)

    def test_native_config_and_real_dataset_masks(self):
        report = self.preflight(gpus=2, batch_size=2)
        self.assertEqual(json.loads(json.dumps(report)), {"samples": 4, "has_weights": True})
        cfg = self.native_config(gpus="2", batch_size="2", max_length="1761")
        self.assertEqual(cfg.data.train_files, str(self.data))
        self.assertIsNone(cfg.data.val_files)
        self.assertEqual(cfg.data.train_batch_size, 2)
        self.assertEqual(cfg.data.max_length, 1761)
        self.assertEqual(cfg.data.train_max_samples, -1)
        self.assertEqual(cfg.trainer.n_gpus_per_node, 2)
        self.assertEqual(cfg.trainer.logger, ["console"])
        self.assertEqual(cfg.trainer.resume_mode, "disable")
        self.assertEqual(cfg.trainer.default_local_dir, str(self.out / "checkpoints"))
        self.assertEqual(cfg.checkpoint.save_contents, ["hf_model"])
        self.assertEqual(cfg.model.path, str(self.model))
        self.assertFalse(cfg.model.trust_remote_code)
        self.assertFalse(cfg.data.ignore_input_ids_mismatch)
        dataset = MultiTurnSFTDataset(cfg.data.train_files, self.tokenizer, cfg.data)
        self.assertEqual(len(dataset), 4)
        for index, row in enumerate(self.rows):
            sample = dataset[index]
            inputs, mask = sample["input_ids"].tolist(), sample["loss_mask"].tolist()
            supervised = [token for token, keep in zip(inputs, mask, strict=True) if keep]
            self.assertEqual(
                self.tokenizer.decode(supervised),
                "".join(message["content"] + "<eos>\n" for message in row["messages"][1::2]),
            )
            self.assertNotIn("receipt", self.tokenizer.decode(supervised))

    def test_one_cpu_update_uses_verl_loss(self):
        cfg = self.native_config()
        dataset = MultiTurnSFTDataset(cfg.data.train_files, self.tokenizer, cfg.data)
        samples = [dataset[0], dataset[1]]
        collated = SFTTensorCollator(cfg.data.pad_mode)(samples)
        model = AutoModelForCausalLM.from_pretrained(
            self.model, trust_remote_code=False, local_files_only=True, attn_implementation="sdpa",
        )
        model.train()
        tracked = model.get_input_embeddings().weight
        original = tracked.detach().clone()
        optimizer = torch.optim.AdamW(model.parameters(), lr=cfg.optim.lr)
        log_probs, expected = [], []
        for sample in samples:
            ids = sample["input_ids"]
            logits = model(input_ids=ids.unsqueeze(0)).logits[0]
            next_ids = torch.roll(ids, shifts=-1)
            per_token = logits.log_softmax(dim=-1).gather(1, next_ids.unsqueeze(1)).squeeze(1)
            log_probs.append(per_token)
            keep = sample["loss_mask"][1:].bool()
            expected.append(torch.nn.functional.cross_entropy(logits[:-1][keep], ids[1:][keep], reduction="sum"))
        outputs = {"log_probs": torch.nested.as_nested_tensor(log_probs, layout=torch.jagged)}
        tokens = collated["loss_mask"].values().sum()
        loss, _ = sft_loss(None, outputs, {**collated, "batch_num_tokens": tokens, "dp_size": 1})
        torch.testing.assert_close(loss, torch.stack(expected).sum() / tokens)
        self.assertTrue(torch.isfinite(loss))
        loss.backward()
        self.assertGreater(tracked.grad.abs().sum().item(), 0)
        optimizer.step()
        self.assertFalse(torch.equal(tracked, original))
        checkpoint = self.root / "cpu-checkpoint"
        model.save_pretrained(checkpoint, max_shard_size="8KB")
        self.tokenizer.save_pretrained(checkpoint)
        self.assertTrue((checkpoint / "model.safetensors.index.json").is_file())
        self.assertIsNotNone(AutoTokenizer.from_pretrained(checkpoint, local_files_only=True).chat_template)
        reloaded = AutoModelForCausalLM.from_pretrained(checkpoint, local_files_only=True)
        torch.testing.assert_close(reloaded.get_input_embeddings().weight, tracked)

    def test_refuse_invalid_inputs_and_incomplete_batches(self):
        for opts in ({"gpus": True}, {"batch_size": 0}, {"max_length": False}):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                self.preflight(**opts)
        for opts in ({"batch_size": 3}, {"gpus": 3}, {"batch_size": 8}):
            with self.subTest(opts=opts), self.assertRaisesRegex(ValueError, "multiple"):
                self.preflight(**opts)
        with self.assertRaisesRegex(ValueError, "token limit"):
            self.preflight(max_length=20)
        with self.assertRaisesRegex(ValueError, "local text chat model"):
            check_sft(self.data, "missing/hub-model", source=self.source)
        with self.assertRaisesRegex(ValueError, "verified local train"):
            check_sft(self.data.parent / "validation.parquet", self.model, source=self.source)
        with self.assertRaisesRegex(ValueError, "only a 'messages' column"):
            self.write_rows([{**row, "label": "a"} for row in self.rows])
            self.preflight()
        self.write_rows(self.rows)
        malformed = deepcopy(self.rows)
        malformed[3]["messages"].pop()
        self.write_rows(malformed)
        with self.assertRaisesRegex(ValueError, "differs from verified"):
            self.preflight()

    def test_refuse_dropped_assistant_text_and_wrong_masks(self):
        template = self.tokenizer.chat_template
        self.tokenizer.chat_template = template.replace("m.content", "(m.content if m.role == 'user' else '')")
        self.tokenizer.save_pretrained(self.model)
        with self.assertRaisesRegex(ValueError, "omits or cannot encode assistant content"):
            self.preflight()
        self.tokenizer.chat_template = template
        self.tokenizer.save_pretrained(self.model)
        official = MultiTurnSFTDataset.__getitem__

        def corrupt_mask(dataset, index):
            sample = official(dataset, index)
            if index == 3:
                sample["loss_mask"][1] = 1
                sample["loss_mask"][-2] = 0
            return sample

        with patch.object(MultiTurnSFTDataset, "__getitem__", corrupt_mask):
            with self.assertRaisesRegex(ValueError, "row 4.*assistant loss mask"):
                self.preflight()

    def test_script_refuses_unexpected_mode_and_existing_output(self):
        result = self.script("--unexpected")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Usage:", result.stderr)
        result = self.script(gpus="0")
        self.assertEqual(result.returncode, 2)
        self.assertIn("GPUS must be a positive integer", result.stderr)
        self.out.symlink_to(self.root / "absent")
        result = self.script("--run")
        self.assertEqual(result.returncode, 2)
        self.assertIn("new directory", result.stderr)
        self.assertFalse((self.root / "absent").exists())

    def test_run_requires_weights_and_visible_gpus(self):
        result = self.script("--run")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires 1 visible CUDA devices", result.stderr)
        self.assertFalse(self.out.exists())
        (self.model / "model.safetensors").unlink()
        self.assertEqual(self.preflight(), {"samples": 4, "has_weights": False})
        result = self.script("--run")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires complete local model weights", result.stderr)
        self.assertFalse(self.out.exists())
