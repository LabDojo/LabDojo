"""Optional offline TRL 1.20.0 SFTTrainer validation tests for synthetic dispatch."""

import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import pyarrow as pa
import pyarrow.parquet as pq
from tokenizers import Tokenizer, decoders, models, pre_tokenizers
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer, GPT2Config, GPT2LMHeadModel, PreTrainedTokenizerFast

from labdojo.evalkit.task import canonical
from labdojo.train import EpisodeSpec, TrainEnv, verify_reward
from labdojo.train.adapters.dialogue import decision, feedback, prompt
from labdojo.train.dispatch import INSPECT, ROUTES
from labdojo.train.selection import select_demonstrations
from labdojo.train.demonstrations import DataPlan, generate
from labdojo.train.sft_data import prepare_sft

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "examples" / "trl" / "sft.py"

GOOD_CHAT_TEMPLATE = (
    "{% for m in messages %}"
    "{% if m.role == 'assistant' %}"
    "{{ 'assistant\\n' }}{% generation %}{{ m.content + eos_token }}{% endgeneration %}{{ '\\n' }}"
    "{% else %}"
    "{{ m.role + '\\n' + m.content + eos_token + '\\n' }}"
    "{% endif %}"
    "{% endfor %}"
    "{% if add_generation_prompt %}{{ 'assistant\\n' }}{% endif %}"
)

NO_MASK_CHAT_TEMPLATE = (
    "{% for m in messages %}{{ m.role + '\\n' + m.content + eos_token + '\\n' }}{% endfor %}"
    "{% if add_generation_prompt %}{{ 'assistant\\n' }}{% endif %}"
)

LAST_ONLY_ASSISTANT_TEMPLATE = (
    "{% for m in messages %}"
    "{% if m.role == 'assistant' and loop.last %}"
    "{{ 'assistant\\n' }}{% generation %}{{ m.content + eos_token }}{% endgeneration %}{{ '\\n' }}"
    "{% else %}"
    "{{ m.role + '\\n' + m.content + eos_token + '\\n' }}"
    "{% endif %}"
    "{% endfor %}"
)

RECEIPT_IN_LOSS_TEMPLATE = (
    "{% for m in messages %}"
    "{% if m.role == 'assistant' or not loop.first %}"
    "{{ m.role + '\\n' }}{% generation %}{{ m.content + eos_token }}{% endgeneration %}{{ '\\n' }}"
    "{% else %}"
    "{{ m.role + '\\n' + m.content + eos_token + '\\n' }}"
    "{% endif %}"
    "{% endfor %}"
)

MERGED_SPAN_WITH_RECEIPT_TEMPLATE = (
    "{{ messages[0].role + '\\n' + messages[0].content + eos_token + '\\n' }}"
    "{{ 'assistant\\n' }}"
    "{% generation %}"
    "{{ messages[1].content + eos_token + '\\n' }}"
    "{{ messages[2].role + '\\n' + messages[2].content + eos_token + '\\n' }}"
    "{{ 'assistant\\n' + messages[3].content + eos_token }}"
    "{% endgeneration %}{{ '\\n' }}"
)


def _load_sft_module():
    spec = importlib.util.spec_from_file_location("labdojo_examples_trl_sft", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build_tokenizer(chat_template=GOOD_CHAT_TEMPLATE):
    chars = sorted(pre_tokenizers.ByteLevel.alphabet())
    engine = Tokenizer(models.BPE(vocab={c: i for i, c in enumerate(chars)}, merges=[]))
    engine.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    engine.decoder = decoders.ByteLevel()
    tokenizer = PreTrainedTokenizerFast(tokenizer_object=engine, eos_token="<eos>", pad_token="<pad>")
    tokenizer.chat_template = chat_template
    return tokenizer


def _save_tiny_chat_model(model_dir, *, chat_template=GOOD_CHAT_TEMPLATE, n_positions=2048, seed=17):
    model_dir = Path(model_dir)
    model_dir.mkdir(parents=True, exist_ok=True)
    tokenizer = _build_tokenizer(chat_template=chat_template)
    torch.manual_seed(seed)
    config = GPT2Config(
        vocab_size=len(tokenizer),
        n_positions=n_positions,
        n_layer=1,
        n_head=2,
        n_embd=32,
        bos_token_id=tokenizer.eos_token_id,
        eos_token_id=tokenizer.eos_token_id,
        pad_token_id=tokenizer.pad_token_id,
        use_cache=False,
    )
    model = GPT2LMHeadModel(config)
    model.save_pretrained(model_dir)
    tokenizer.save_pretrained(model_dir)
    return model_dir


def _real_dispatch_rows(seeds):
    candidates = []
    for seed in seeds:
        spec = EpisodeSpec("dispatch", seed, lang="en", max_turns=4)
        env = TrainEnv()
        try:
            view = env.reset(spec)
            messages = list(prompt(view))
            inspect_text = canonical(INSPECT)
            step1 = env.step(decision(inspect_text))
            messages.append({"role": "assistant", "content": inspect_text})
            messages.append(feedback(step1))
            routes = step1.receipt["event"]["observation"]["routes"]
            best = min(ROUTES, key=lambda name: sum(routes[name].values()))
            submit_text = canonical({"submit": {"route": best}})
            step2 = env.step(decision(submit_text))
            if not step2.terminated:
                raise AssertionError("expected dispatch submit to terminate")
            messages.append({"role": "assistant", "content": submit_text})
            grade = verify_reward(env.finish(), spec)
        finally:
            env.close()
        candidates.append({"scenario": f"dispatch:{seed}", "passed": bool(grade["strict_pass"]), "messages": messages})

    rows, counts = select_demonstrations(candidates)
    if counts["selected"] != len(seeds):
        raise AssertionError(f"unexpected selection counts: {counts}")
    return rows


def _write_train_parquet(data_dir, rows):
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(rows)
    pq.write_table(table, data_dir / "train.parquet")
    return data_dir


class OptionalTrainTrlSftTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sft = _load_sft_module()
        cls.tmp = TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root = Path(cls.tmp.name)
        cls.source = cls.root / "teacher"
        cls.data_dir = cls.root / "data"
        cls.plan = DataPlan(4, 2)
        cls.pin = generate(cls.source, cls.plan, strategies=["total_time"])["manifest_sha256"]
        prepare_sft(cls.source, cls.data_dir, cls.pin)
        cls.rows = pq.ParquetFile(cls.data_dir / "train.parquet").read().to_pylist()
        # Put poisoned validation artifacts in DATA_DIR to prove sft.py never scans them.
        (cls.data_dir / "validation.parquet").write_bytes(b"corrupted-not-parquet")
        val_dir = cls.data_dir / "validation"
        val_dir.mkdir()
        (val_dir / "poison.parquet").write_bytes(b"must-never-be-read")
        cls.model_dir = _save_tiny_chat_model(cls.root / "tiny_model")

    def _cli_env(self):
        env = dict(os.environ)
        env.update(
            HF_HUB_OFFLINE="1",
            HF_DATASETS_OFFLINE="1",
            TRANSFORMERS_OFFLINE="1",
            TOKENIZERS_PARALLELISM="false",
            OMP_NUM_THREADS="1",
            WANDB_MODE="disabled",
        )
        return env

    def test_cli_preflight_default_does_not_train_or_scan_validation(self):
        out_dir = self.root / "preflight_out"
        cmd = [
            sys.executable,
            "-B",
            str(SCRIPT_PATH),
            "--source", str(self.source),
            "--expected", self.pin,
            "--data",
            str(self.data_dir),
            "--model",
            str(self.model_dir),
            "--out",
            str(out_dir),
        ]
        result = subprocess.run(cmd, env=self._cli_env(), text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        report = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(report["mode"], "preflight")
        self.assertIs(report["executed"], False)
        self.assertEqual(report["trl_version"], "1.20.0")
        self.assertEqual(report["device"], "cpu")
        self.assertEqual(report["examples"], len(self.rows))
        self.assertTrue(report["assistant_only_loss"])
        self.assertGreater(report["supervised_tokens"], 0)
        self.assertLess(report["supervised_tokens"], report["total_tokens"])
        self.assertFalse(out_dir.exists())

    def test_real_trl_sft_single_step_cpu_update_and_reload(self):
        out_dir = self.root / "trained_out"
        # Block verl in the actual training subprocess, irrespective of other tests in this process.
        cmd = [
            sys.executable,
            "-B",
            "-c",
            "import runpy, sys; del sys.argv[0]; sys.modules['verl'] = None; "
            "runpy.run_path(sys.argv[0], run_name='__main__')",
            str(SCRIPT_PATH),
            "--source", str(self.source),
            "--expected", self.pin,
            "--data",
            str(self.data_dir),
            "--model",
            str(self.model_dir),
            "--out",
            str(out_dir),
            "--run",
            "--max-steps",
            "1",
            "--batch-size",
            "2",
            "--learning-rate",
            "1e-3",
            "--seed",
            "17",
        ]
        result = subprocess.run(cmd, env=self._cli_env(), text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        report = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(report["mode"], "run")
        self.assertIs(report["executed"], True)
        self.assertEqual(report["trl_version"], "1.20.0")
        self.assertEqual(report["device"], "cpu")
        self.assertEqual(report["global_step"], 1)
        self.assertNotEqual(report["before_sha256"], report["after_sha256"])
        self.assertTrue((out_dir / "sft_report.json").is_file())
        self.assertTrue((out_dir / "config.json").is_file())
        self.assertTrue((out_dir / "tokenizer_config.json").is_file())

        # Reload updated model strictly offline without remote code and verify exact weights and forward pass.
        reloaded_model = AutoModelForCausalLM.from_pretrained(
            str(out_dir), local_files_only=True, trust_remote_code=False
        )
        reloaded_tok = AutoTokenizer.from_pretrained(
            str(out_dir), local_files_only=True, trust_remote_code=False
        )
        reloaded_sha = self.sft._weights_sha256(reloaded_model)
        self.assertEqual(reloaded_sha, report["after_sha256"])
        self.assertNotEqual(reloaded_sha, report["before_sha256"])

        sample_ids = reloaded_tok.apply_chat_template(
            self.rows[0]["messages"], tokenize=True, return_dict=True
        )["input_ids"]
        with torch.no_grad():
            logits = reloaded_model(input_ids=torch.tensor([sample_ids])).logits
        self.assertTrue(torch.isfinite(logits).all().item())

        # Reusing an existing output directory must be refused.
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.sft.run_sft(
                source=self.source,
                data_dir=self.data_dir,
                model_dir=self.model_dir,
                out_dir=out_dir,
                run=False,
            )

    def test_tool_supervision_matches_live_grpo_and_checkpoint_reloads(self):
        from examples.trl.grpo import build_trainer
        from examples.trl.tiny_model import build
        from labdojo.train.adapters.trl_env import LabDojoEnv, dispatch_rows, tool_examples

        # No seed, label, or private record is needed to render the two supervised calls.
        demos = tool_examples(self.rows)
        for seed, demo in zip(self.plan.split()["train"], demos, strict=True):
            env = LabDojoEnv()
            first = dispatch_rows(1, 1)["train"][0]["prompt"]
            initial = env.reset(prompt=first, dispatch_seed=seed)
            start, inspect, observed, submit = demo["messages"]
            self.assertEqual(start["content"], first[0]["content"] + initial)
            self.assertEqual(observed, {"role": "tool", "name": "inspect", "content": env.inspect()})
            self.assertEqual(inspect["tool_calls"][0]["function"]["name"], "inspect")
            choice = submit["tool_calls"][0]["function"]
            self.assertEqual(choice["name"], "submit")
            env.submit(**json.loads(choice["arguments"]))
            self.assertEqual(env.get_reward(), 1.0)
            self.assertNotIn("dispatch_seed", canonical(demo))

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            model, checkpoint = root / "policy", root / "sft"
            build(self.data_dir, model, source=self.source, tools=True)
            result = self.sft.run_sft(source=self.source, data_dir=self.data_dir, model_dir=model, out_dir=checkpoint,
                                      run=True, tools=True, max_steps=1)
            self.assertEqual(result["protocol"], "tools")
            self.assertNotEqual(result["before_sha256"], result["after_sha256"])
            tokenizer = AutoTokenizer.from_pretrained(checkpoint, local_files_only=True)
            reloaded = AutoModelForCausalLM.from_pretrained(checkpoint, local_files_only=True)
            trainer = build_trainer(reloaded, tokenizer, output_dir=root / "grpo",
                                    train_size=2, validation_size=1, max_completion_length=16)
            self.assertEqual({t.__name__ for t in trainer.tools}, {"inspect", "submit"})
            # Native generation runs on the model. Random text has no guaranteed positive reward.
            self.assertEqual(trainer.train().global_step, 1)
            self.assertEqual(len(trainer._logs["rewards"]["LabDojoEnv"]), 2)

    def test_rejects_tools_with_a_plain_json_template(self):
        with self.assertRaises(ValueError):
            self.sft.run_sft(source=self.source, data_dir=self.data_dir, model_dir=self.model_dir, tools=True,
                              out_dir=self.root / "bad-tool-model")

    def test_assistant_only_mask_excludes_prompt_and_receipt_exactly(self):
        tokenizer = AutoTokenizer.from_pretrained(
            str(self.model_dir), local_files_only=True, trust_remote_code=False
        )
        expected, stats = self.sft._verify_masks_and_lengths(
            self.rows, tokenizer, None, 2048, 2048
        )
        self.assertEqual(len(expected), len(self.rows))
        self.assertLessEqual(stats["max_seq_len"], 2048)
        for row, exp in zip(self.rows, expected, strict=True):
            (s0, e0), (s1, e1) = exp["spans"]
            labels = exp["labels"]
            ids = exp["input_ids"]
            # Every token outside the two assistant spans is masked with -100.
            self.assertTrue(all(lbl == -100 for lbl in labels[:s0]))
            self.assertTrue(all(lbl == -100 for lbl in labels[e0:s1]))
            self.assertTrue(all(lbl == -100 for lbl in labels[e1:]))
            # Both assistant spans match input_ids and decode to the exact inspect/submit JSON.
            self.assertEqual(labels[s0:e0], ids[s0:e0])
            self.assertEqual(labels[s1:e1], ids[s1:e1])
            self.assertEqual(
                tokenizer.decode(ids[s0:e0], skip_special_tokens=True).strip(),
                row["messages"][1]["content"],
            )
            self.assertEqual(
                tokenizer.decode(ids[s1:e1], skip_special_tokens=True).strip(),
                row["messages"][3]["content"],
            )
            self.assertIn(row["messages"][2]["content"], tokenizer.decode(ids[e0:s1], skip_special_tokens=True))

    def test_rejects_missing_partial_and_receipt_leaking_masks(self):
        bad_templates = [
            ("missing_template", None),
            ("no_generation_markers", NO_MASK_CHAT_TEMPLATE),
            ("missing_first_assistant_span", LAST_ONLY_ASSISTANT_TEMPLATE),
            ("receipt_in_loss_separate_span", RECEIPT_IN_LOSS_TEMPLATE),
            ("receipt_merged_into_assistant_span", MERGED_SPAN_WITH_RECEIPT_TEMPLATE),
        ]
        for name, template in bad_templates:
            with self.subTest(template_case=name), TemporaryDirectory() as tmp:
                bad_model = _save_tiny_chat_model(Path(tmp) / "model", chat_template=template)
                with self.assertRaises(ValueError):
                    self.sft.run_sft(
                        source=self.source,
                        data_dir=self.data_dir,
                        model_dir=bad_model,
                        out_dir=Path(tmp) / "out",
                        run=False,
                    )

    def test_rejects_truncation_by_max_length_and_model_context(self):
        with TemporaryDirectory() as tmp:
            # max_length shorter than the dispatch dialogue must fail instead of silently truncating.
            with self.assertRaisesRegex(ValueError, "truncation"):
                self.sft.run_sft(
                    source=self.source,
                    data_dir=self.data_dir,
                    model_dir=self.model_dir,
                    out_dir=Path(tmp) / "out_short",
                    run=False,
                    max_length=512,
                )

            # Model position limit shorter than the dispatch dialogue must also fail.
            short_ctx_model = _save_tiny_chat_model(Path(tmp) / "short_ctx_model", n_positions=512)
            with self.assertRaisesRegex(ValueError, "context limit"):
                self.sft.run_sft(
                    source=self.source,
                    data_dir=self.data_dir,
                    model_dir=short_ctx_model,
                    out_dir=Path(tmp) / "out_ctx",
                    run=False,
                    max_length=2048,
                )

    def test_held_out_data_cannot_be_used_for_sft_or_tokenizer(self):
        from examples.trl.tiny_model import build

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            held = _real_dispatch_rows(self.plan.split()["validation"])
            data = _write_train_parquet(root / "transplanted", held)
            for operation in (
                lambda: build(data, root / "base", source=self.source),
                lambda: self.sft.run_sft(source=self.source, data_dir=data, model_dir=self.model_dir,
                                         out_dir=root / "checkpoint", run=True),
            ):
                with self.assertRaisesRegex(ValueError, "differs from verified"):
                    operation()
            self.assertFalse((root / "base").exists())
            self.assertFalse((root / "checkpoint").exists())

    def test_model_architecture_and_token_bounds(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for field, value, error in (("is_encoder_decoder", True, "causal language model"),
                                        ("vocab_size", 3, "model vocabulary")):
                model = _save_tiny_chat_model(root / field)
                config = json.loads((model / "config.json").read_text())
                config[field] = value
                (model / "config.json").write_text(json.dumps(config))
                with self.assertRaisesRegex(ValueError, error):
                    self.sft.run_sft(source=self.source, data_dir=self.data_dir, model_dir=model,
                                     out_dir=root / "out")

    def test_rejects_abnormal_data_and_untrusted_models(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            # Extra column in train.parquet.
            extra_col_dir = tmp_path / "extra_col"
            extra_col_dir.mkdir()
            pq.write_table(
                pa.Table.from_pylist([{"messages": self.rows[0]["messages"], "answer": "A"}]),
                extra_col_dir / "train.parquet",
            )
            with self.assertRaisesRegex(ValueError, "only a 'messages' column"):
                self.sft.run_sft(source=self.source, data_dir=extra_col_dir, model_dir=self.model_dir, out_dir=tmp_path / "o1")

            # Empty train.parquet.
            empty_dir = tmp_path / "empty_data"
            empty_dir.mkdir()
            schema = pa.Table.from_pylist(self.rows[:1]).schema
            pq.write_table(pa.Table.from_pylist([], schema=schema), empty_dir / "train.parquet")
            with self.assertRaisesRegex(ValueError, "at least one"):
                self.sft.run_sft(source=self.source, data_dir=empty_dir, model_dir=self.model_dir, out_dir=tmp_path / "o2")

            # Wrong submitted route in messages[3].
            wrong_row = copy.deepcopy(self.rows[0])
            cur_route = json.loads(wrong_row["messages"][3]["content"])["submit"]["route"]
            wrong_row["messages"][3]["content"] = canonical(
                {"submit": {"route": "B" if cur_route == "A" else "A"}}
            )
            wrong_dir = _write_train_parquet(tmp_path / "wrong_route", [wrong_row])
            with self.assertRaises(ValueError):
                self.sft.run_sft(source=self.source, data_dir=wrong_dir, model_dir=self.model_dir, out_dir=tmp_path / "o3")

            # Non-two-step (3-step redundant) demonstration in train.parquet.
            three_step = copy.deepcopy(self.rows[0])
            three_step["messages"] = three_step["messages"][:3] + three_step["messages"][1:]
            three_dir = _write_train_parquet(tmp_path / "three_step", [three_step])
            with self.assertRaisesRegex(ValueError, "differs from verified"):
                self.sft.run_sft(source=self.source, data_dir=three_dir, model_dir=self.model_dir, out_dir=tmp_path / "o4")

            # Tool-calling role or tool_calls fields are forbidden.
            tool_row = copy.deepcopy(self.rows[0])
            tool_row["messages"][2]["role"] = "tool"
            tool_dir = _write_train_parquet(tmp_path / "tool_role", [tool_row])
            with self.assertRaises(ValueError):
                self.sft.run_sft(source=self.source, data_dir=tool_dir, model_dir=self.model_dir, out_dir=tmp_path / "o5")

            # Duplicate observation across rows.
            dup_dir = _write_train_parquet(tmp_path / "dup_obs", [self.rows[0], copy.deepcopy(self.rows[0])])
            with self.assertRaisesRegex(ValueError, "differs from verified"):
                self.sft.run_sft(source=self.source, data_dir=dup_dir, model_dir=self.model_dir, out_dir=tmp_path / "o6")

            # Symlinked train.parquet refused.
            sym_dir = tmp_path / "sym_data"
            sym_dir.mkdir()
            (sym_dir / "train.parquet").symlink_to(self.data_dir / "train.parquet")
            with self.assertRaisesRegex(ValueError, "regular local file"):
                self.sft.run_sft(source=self.source, data_dir=sym_dir, model_dir=self.model_dir, out_dir=tmp_path / "o7")

            # Remote Hub repo ID string refused without attempting download.
            with self.assertRaisesRegex(ValueError, "existing local directory"):
                self.sft.run_sft(
                    source=self.source,
                    data_dir=self.data_dir,
                    model_dir="Qwen/Qwen2.5-0.5B-Instruct",
                    out_dir=tmp_path / "o8",
                )

            # Local model containing auto_map remote code refused.
            remote_code_model = _save_tiny_chat_model(tmp_path / "remote_code_model")
            cfg_path = remote_code_model / "config.json"
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg["auto_map"] = {"AutoModelForCausalLM": "modeling_custom.CustomLM"}
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "auto_map"):
                self.sft.run_sft(source=self.source, data_dir=self.data_dir, model_dir=remote_code_model, out_dir=tmp_path / "o9")


if __name__ == "__main__":
    unittest.main()
