"""Check the handoff from verified demonstrations to a local model and native verl."""

from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from hydra import compose, initialize_config_dir
from omegaconf import OmegaConf
from omegaconf.errors import InterpolationResolutionError
import pyarrow as pa
import pyarrow.parquet as pq
from transformers import GPT2Config, GPT2LMHeadModel

from labdojo.evalkit.task import canonical
from labdojo.tests.optional_train_verl import _tokenizer
from labdojo.train.adapters.dialogue import row
from labdojo.train.adapters.local_chat import local_chat
from labdojo.train.adapters.recipe import _verified
from labdojo.train.adapters.sft import check_sft
from labdojo.train.demonstrations import DataPlan, generate
from labdojo.train.sft_data import prepare_rl, prepare_sft, verify_sft
from labdojo.train.traces import read_json


class HandoffTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.archive = self.root / "demonstrations"
        self.plan = DataPlan(8, 2, 43)
        self.pin = generate(self.archive, self.plan, strategies=["total_time"])["manifest_sha256"]

    def test_local_generation_and_verified_multi_turn_dataset(self):
        model = self.root / "local"
        tokenizer = _tokenizer()
        tokenizer.save_pretrained(model)
        config = GPT2Config(vocab_size=len(tokenizer), n_positions=2048, n_layer=1, n_head=1, n_embd=16,
                            bos_token_id=tokenizer.eos_token_id, eos_token_id=tokenizer.eos_token_id,
                            pad_token_id=tokenizer.pad_token_id)
        GPT2LMHeadModel(config).save_pretrained(model)
        predict = local_chat(model, max_new_tokens=3)
        self.assertIsNone(predict(row(1, 0, "train")["prompt"]))
        with self.assertRaisesRegex(ValueError, "context"):
            predict([{"role": "user", "content": "X" * 2050}])
        prepared = self.root / "sft"
        description = prepare_sft(self.archive, prepared, self.pin)
        self.assertEqual(description["examples"], 8)
        self.assertEqual(description, verify_sft(self.archive, prepared, self.pin))
        self.assertEqual(check_sft(prepared / "train.parquet", model, source=self.archive), {"samples": 8, "has_weights": True})
        expected = [json.loads(line) for line in (self.archive / "samples.jsonl").read_text().splitlines()]
        self.assertEqual(pq.ParquetFile(prepared / "train.parquet").read().to_pylist(), expected)

    def test_recomputed_parquet_hash_cannot_hide_edits_or_extra_columns(self):
        prepared = self.root / "sft"
        description = prepare_sft(self.archive, prepared, self.pin)
        file = prepared / "train.parquet"
        rows = pq.ParquetFile(file).read().to_pylist()
        rows[0]["messages"][2]["content"] = "fictional observation"
        for table in (pa.Table.from_pylist(rows), pa.Table.from_pylist(rows).append_column("seed", pa.array(range(8)))):
            pq.write_table(table, file)
            description["parquet_sha256"] = sha256(file.read_bytes()).hexdigest()
            (prepared / "recipe.json").write_text(canonical(description), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "differs from verified"):
                verify_sft(self.archive, prepared, self.pin)

    def test_both_trainers_reject_held_out_replays_even_with_new_file_hash(self):
        from labdojo.train.adapters.sft import _training_messages
        from labdojo.train.adapters.trl_sft import _load_train_rows
        from labdojo.train.demonstrations import assess, _candidate

        target = self.root / "transplanted"
        recipe = prepare_sft(self.archive, target, self.pin)
        held = self.root / "validation"
        assess(self.archive, held, strategies=["total_time"])
        seed = self.plan.split()["validation"][0]
        record = read_json(held / "private" / "0.json")
        sample = _candidate(record, seed, "total_time", set())
        self.assertTrue(sample["passed"])
        routes = json.loads(sample["messages"][2]["content"])["receipt"]["event"]["observation"]["routes"]
        self.assertGreaterEqual(max(route["delay_s"] for route in routes.values()), 26)
        file = target / "train.parquet"
        saved = pq.ParquetFile(file).read().to_pylist()
        saved[0] = {"messages": sample["messages"]}
        pq.write_table(pa.Table.from_pylist(saved), file)
        recipe["parquet_sha256"] = sha256(file.read_bytes()).hexdigest()
        (target / "recipe.json").write_text(canonical(recipe))
        for loader, path in ((_training_messages, file), (_load_train_rows, target)):
            with self.assertRaisesRegex(ValueError, "differs from verified"):
                loader(path, source=self.archive, expected=self.pin)
            with self.assertRaisesRegex(ValueError, "validation runs cannot supply"):
                loader(path, source=held)

    def test_native_grpo_reuses_exact_split_but_no_teacher_actions(self):
        target = self.root / "rl input"
        with self.assertRaises(ValueError):
            prepare_rl(self.archive, target, self.pin, gpus=3)
        self.assertFalse(target.exists())
        recipe = prepare_rl(self.archive, target, self.pin, gpus=2)
        self.assertEqual(recipe["manifest_sha256"], self.pin)
        self.assertEqual(_verified(target)["data_sha256"], recipe["data_sha256"])
        expected = read_json(self.archive / "manifest.json")["split"]
        for name, seeds in expected.items():
            rows = pq.ParquetFile(target / f"{name}.parquet").read().to_pylist()
            self.assertEqual([r["extra_info"]["seed"] for r in rows], seeds)
            for i, r in enumerate(rows):
                self.assertEqual(r, row(seeds[i], i, name))
                self.assertEqual([m["role"] for m in r["prompt"]], ["user"])
        with initialize_config_dir(config_dir=str((target / "config").resolve()), version_base=None):
            config = compose(config_name="labdojo_grpo", overrides=["hydra.searchpath=[pkg://verl.trainer.config]"])
        with patch.dict(os.environ):
            os.environ.pop("LABDOJO_RL_MODEL", None)
            with self.assertRaises(InterpolationResolutionError):
                _ = config.actor_rollout_ref.model.path
        config.actor_rollout_ref.model.path = "/local/example"
        resolved = OmegaConf.to_container(config, resolve=True)
        self.assertEqual(resolved["actor_rollout_ref"]["model"]["path"], "/local/example")
        self.assertEqual(resolved["actor_rollout_ref"]["rollout"]["agent"]["default_agent_loop"], "labdojo")
        self.assertEqual(resolved["trainer"]["n_gpus_per_node"], 2)
        self.assertEqual(resolved["data"]["seed"], 43)
        self.assertEqual(resolved["algorithm"]["adv_estimator"], "grpo")


if __name__ == "__main__":
    unittest.main()
