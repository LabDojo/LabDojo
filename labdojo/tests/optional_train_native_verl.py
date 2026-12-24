"""Offline validation tests for the native verl 0.10 GRPO config and launcher."""

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import hydra
from omegaconf import OmegaConf
import pyarrow as pa
import pyarrow.parquet as pq
from tokenizers import Tokenizer, decoders, models, pre_tokenizers
from transformers import GPT2Config, PreTrainedTokenizerFast
import verl
from verl.experimental.agent_loop import agent_loop as verl_agent_loop
from verl.experimental.agent_loop.agent_loop import AgentLoopBase, DictConfigWrap, resolve_config_path
from verl.trainer.ppo.utils import need_critic, need_reference_policy
from verl.utils.config import validate_config
from verl.utils.dataset.rl_dataset import RLHFDataset
from verl.workers.rollout.replica import TokenOutput

from labdojo.evalkit.task import canonical
from labdojo.train.adapters.recipe import overrides, prepare
from labdojo.train.adapters.verl import LabDojoAgentLoop
from labdojo.train.dispatch import INSPECT, features
from labdojo.train.env import EpisodeSpec, TrainEnv

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "examples" / "verl" / "config"
CONFIG_FILE = CONFIG_DIR / "labdojo_grpo.yaml"
SCRIPT_FILE = REPO_ROOT / "examples" / "verl" / "grpo.sh"


def _local_tokenizer():
    chars = sorted(pre_tokenizers.ByteLevel.alphabet())
    engine = Tokenizer(models.BPE(vocab={ch: idx for idx, ch in enumerate(chars)}, merges=[]))
    engine.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    engine.decoder = decoders.ByteLevel()
    tokenizer = PreTrainedTokenizerFast(tokenizer_object=engine, eos_token="<eos>", pad_token="<pad>")
    tokenizer.chat_template = (
        "{% for m in messages %}{{m.role + '\\n' + m.content + eos_token + '\\n'}}{% endfor %}"
        "{% if add_generation_prompt %}{{'assistant\\n'}}{% endif %}"
    )
    return tokenizer


def _save_offline_model(folder, tokenizer):
    folder.mkdir(parents=True, exist_ok=True)
    tokenizer.save_pretrained(folder)
    config = GPT2Config(
        vocab_size=len(tokenizer),
        n_positions=4096,
        n_layer=1,
        n_head=1,
        n_embd=16,
        bos_token_id=tokenizer.bos_token_id,
        eos_token_id=tokenizer.eos_token_id,
        pad_token_id=tokenizer.pad_token_id,
        use_cache=False,
    )
    config.save_pretrained(folder)


class _OfflineMockServer:
    def __init__(self, tokenizer, replies):
        self.tokenizer = tokenizer
        self.replies = iter(replies)

    async def generate(self, *, request_id, prompt_ids, sampling_params, priority):
        cap = sampling_params.pop("max_tokens")
        tokens = self.tokenizer.encode(next(self.replies) + "<eos>", add_special_tokens=False)
        if len(tokens) > cap:
            raise AssertionError("mock reply exceeded max_tokens")
        return TokenOutput(
            token_ids=tokens,
            stop_reason="completed",
            log_probs=[-0.125] * len(tokens) if sampling_params.get("logprobs") else None,
        )


def _offline_env(extra=None):
    env = {
        **os.environ,
        "HF_HUB_OFFLINE": "1",
        "HF_DATASETS_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "TOKENIZERS_PARALLELISM": "false",
        "OMP_NUM_THREADS": "1",
        "PYTHON": sys.executable,
    }
    env.pop("GPUS", None)
    env.pop("NODES", None)
    env.pop("RAY_ADDRESS", None)
    env.pop("LABDOJO_RL_DIR", None)
    env.pop("LABDOJO_RL_MODEL", None)
    if extra:
        for key, value in extra.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
    return env


def _run_grpo_sh(args, *, extra_env=None):
    return subprocess.run(
        ["bash", str(SCRIPT_FILE), *args],
        cwd=REPO_ROOT,
        env=_offline_env(extra_env),
        text=True,
        capture_output=True,
    )


class NativeVerlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = Path(tmp.name)
        cls.root = cls.tmp / "dispatch data"
        cls.model = cls.tmp / "local chat model"
        prepare(cls.root, 16, 8, 17)
        cls.tokenizer = _local_tokenizer()
        _save_offline_model(cls.model, cls.tokenizer)

    def _compose_recipe(self, root, model, gpus, nodes):
        opts = overrides(root.resolve(), model.resolve(), gpus, nodes)
        with hydra.initialize_config_dir(
            config_dir=str(Path(verl.__file__).parent / "trainer/config"),
            version_base=None,
        ):
            return hydra.compose(config_name="ppo_trainer", overrides=opts)

    def test_native_yaml_resolves_via_main_ppo_and_matches_recipe(self):
        self.assertTrue(CONFIG_FILE.is_file())
        resolved_root = self.root.resolve()
        resolved_model = self.model.resolve()
        base_cmd = [
            sys.executable,
            "-B",
            "-m",
            "verl.trainer.main_ppo",
            "--config-dir",
            str(CONFIG_DIR),
            "--config-name",
            "labdojo_grpo",
        ]
        quoted_model = json.dumps(str(resolved_model), ensure_ascii=False)

        # Direct native resolution with LABDOJO_RL_DIR and explicit model path.
        job_res = subprocess.run(
            [*base_cmd, f"actor_rollout_ref.model.path={quoted_model}", "--cfg", "job", "--resolve"],
            cwd=REPO_ROOT,
            env=_offline_env({"LABDOJO_RL_DIR": str(resolved_root)}),
            text=True,
            capture_output=True,
        )
        self.assertEqual(job_res.returncode, 0, job_res.stderr)
        cfg = OmegaConf.create(job_res.stdout)
        validate_config(cfg, use_reference_policy=need_reference_policy(cfg), use_critic=need_critic(cfg))

        expected = self._compose_recipe(resolved_root, resolved_model, 2, 1)
        self.assertEqual(
            OmegaConf.to_container(cfg, resolve=True),
            OmegaConf.to_container(expected, resolve=True),
        )
        self.assertEqual(cfg.algorithm.adv_estimator, "grpo")
        self.assertFalse(cfg.algorithm.use_kl_in_reward)
        self.assertFalse(cfg.data.trust_remote_code)
        self.assertFalse(cfg.actor_rollout_ref.model.trust_remote_code)
        self.assertTrue(cfg.actor_rollout_ref.rollout.multi_turn.enable)
        self.assertEqual(cfg.actor_rollout_ref.rollout.agent.default_agent_loop, "labdojo")
        self.assertEqual(cfg.actor_rollout_ref.rollout.agent.agent_loop_config_path, str(resolved_root / "loop.yaml"))
        self.assertEqual(cfg.trainer.n_gpus_per_node, 2)
        self.assertEqual(cfg.trainer.nnodes, 1)
        self.assertEqual(cfg.trainer.default_local_dir, str(resolved_root / "checkpoints"))

        # Check hydra.run.dir resolves under LABDOJO_RL_DIR without creating output folders.
        hydra_res = subprocess.run(
            [*base_cmd, f"actor_rollout_ref.model.path={quoted_model}", "--cfg", "hydra", "--resolve"],
            cwd=REPO_ROOT,
            env=_offline_env({"LABDOJO_RL_DIR": str(resolved_root)}),
            text=True,
            capture_output=True,
        )
        self.assertEqual(hydra_res.returncode, 0, hydra_res.stderr)
        hydra_cfg = OmegaConf.create(hydra_res.stdout)
        self.assertEqual(hydra_cfg.hydra.run.dir, str(resolved_root / "run"))
        self.assertFalse((resolved_root / "run").exists())
        self.assertFalse((resolved_root / "checkpoints").exists())

        # An omitted model must fail resolution instead of inheriting the base path.
        no_model = subprocess.run(
            [*base_cmd, "--cfg", "job", "--resolve"],
            cwd=REPO_ROOT,
            env=_offline_env({"LABDOJO_RL_DIR": str(resolved_root)}),
            text=True,
            capture_output=True,
        )
        self.assertNotEqual(no_model.returncode, 0)
        self.assertIn("LABDOJO_RL_MODEL", no_model.stderr)

        no_dir = subprocess.run(
            [*base_cmd, f"actor_rollout_ref.model.path={quoted_model}", "--cfg", "job", "--resolve"],
            cwd=REPO_ROOT,
            env=_offline_env({"LABDOJO_RL_DIR": None}),
            text=True,
            capture_output=True,
        )
        self.assertNotEqual(no_dir.returncode, 0)

    def test_grpo_sh_resolves_defaults_and_custom_topology_without_wrapper(self):
        script_text = SCRIPT_FILE.read_text(encoding="utf-8")
        self.assertIn("verl.trainer.main_ppo", script_text)
        self.assertIn("--cfg job --resolve", script_text)
        self.assertNotIn("labdojo train verl", script_text)
        self.assertNotIn("recipe.launch", script_text)

        # Default GPUS=2, NODES=1.
        res = _run_grpo_sh([str(self.root), str(self.model)])
        self.assertEqual(res.returncode, 0, res.stderr)
        cfg = OmegaConf.create(res.stdout)
        validate_config(cfg, use_reference_policy=need_reference_policy(cfg), use_critic=need_critic(cfg))
        expected = self._compose_recipe(self.root, self.model, 2, 1)
        self.assertEqual(
            OmegaConf.to_container(cfg, resolve=True),
            OmegaConf.to_container(expected, resolve=True),
        )
        self.assertFalse((self.root / "run").exists())
        self.assertFalse((self.root / "checkpoints").exists())

        # Custom GPUS=4, NODES=2.
        scaled = _run_grpo_sh([str(self.root), str(self.model)], extra_env={"GPUS": "4", "NODES": "2"})
        self.assertEqual(scaled.returncode, 0, scaled.stderr)
        scaled_cfg = OmegaConf.create(scaled.stdout)
        validate_config(
            scaled_cfg,
            use_reference_policy=need_reference_policy(scaled_cfg),
            use_critic=need_critic(scaled_cfg),
        )
        expected_scaled = self._compose_recipe(self.root, self.model, 4, 2)
        self.assertEqual(
            OmegaConf.to_container(scaled_cfg, resolve=True),
            OmegaConf.to_container(expected_scaled, resolve=True),
        )
        self.assertEqual(scaled_cfg.trainer.n_gpus_per_node, 4)
        self.assertEqual(scaled_cfg.trainer.nnodes, 2)
        self.assertEqual(scaled_cfg.actor_rollout_ref.rollout.agent.num_workers, 16)

    def test_load_dispatch_data_and_verify_agent_loop_registration(self):
        res = _run_grpo_sh([str(self.root), str(self.model)])
        self.assertEqual(res.returncode, 0, res.stderr)
        cfg = OmegaConf.create(res.stdout)

        train_ds = RLHFDataset(cfg.data.train_files, self.tokenizer, cfg.data)
        val_ds = RLHFDataset(cfg.data.val_files, self.tokenizer, cfg.data)
        self.assertEqual((len(train_ds), len(val_ds)), (16, 8))

        train_seeds = set()
        for idx in range(len(train_ds)):
            item = train_ds[idx]
            self.assertEqual(item["data_source"], "labdojo/dispatch")
            self.assertEqual(item["agent_name"], "labdojo")
            self.assertEqual(item["extra_info"]["partition"], "train")
            self.assertNotIn("answer", item["extra_info"])
            self.assertNotIn("reward_model", item)
            seed = item["extra_info"]["seed"]
            self.assertTrue(0 <= seed < 1000)
            train_seeds.add(seed)

        val_seeds = set()
        for idx in range(len(val_ds)):
            item = val_ds[idx]
            self.assertEqual(item["data_source"], "labdojo/dispatch")
            self.assertEqual(item["agent_name"], "labdojo")
            self.assertEqual(item["extra_info"]["partition"], "validation")
            seed = item["extra_info"]["seed"]
            self.assertTrue(0 <= seed < 1000)
            val_seeds.add(seed)
        self.assertEqual((len(train_seeds), len(val_seeds)), (16, 8))
        self.assertTrue(train_seeds.isdisjoint(val_seeds))

        # Verify AgentLoop registration mirrors AgentLoopWorker.__init__ without starting Ray/GPU.
        loop_path = resolve_config_path(cfg.actor_rollout_ref.rollout.agent.agent_loop_config_path)
        loop_configs = OmegaConf.load(loop_path)
        self.assertEqual(len(loop_configs), 1)
        entry = loop_configs[0]
        self.assertEqual(entry.name, cfg.actor_rollout_ref.rollout.agent.default_agent_loop)
        self.assertEqual(entry._target_, "labdojo.train.adapters.verl.LabDojoAgentLoop")

        previous = verl_agent_loop._agent_loop_registry.get(entry.name)
        def _restore():
            if previous is None:
                verl_agent_loop._agent_loop_registry.pop(entry.name, None)
            else:
                verl_agent_loop._agent_loop_registry[entry.name] = previous
        self.addCleanup(_restore)

        verl_agent_loop._agent_loop_registry[entry.name] = entry
        self.assertIn("labdojo", verl_agent_loop._agent_loop_registry)
        registered = verl_agent_loop._agent_loop_registry["labdojo"]

        sample = train_ds[0]
        env = TrainEnv()
        try:
            env.reset(EpisodeSpec("dispatch", sample["extra_info"]["seed"]))
            a, b = features(env.step(INSPECT).view)
        finally:
            env.close()
        best = "A" if sum(a) < sum(b) else "B"
        server = _OfflineMockServer(self.tokenizer, [canonical(INSPECT), canonical({"submit": {"route": best}})])
        async def _run_registered_loop():
            loop = hydra.utils.instantiate(
                registered,
                trainer_config=DictConfigWrap(cfg),
                server_manager=server,
                tokenizer=self.tokenizer,
                processor=None,
                dataset_cls=RLHFDataset,
                data_config=DictConfigWrap(cfg.data),
                hf_model_type=None,
            )
            self.assertIsInstance(loop, LabDojoAgentLoop)
            self.assertIsInstance(loop, AgentLoopBase)
            self.assertTrue(loop.merges_context_messages)
            return await loop.run({"logprobs": True}, **sample)

        output = asyncio.run(_run_registered_loop())
        self.assertEqual(output.reward_score, 1.0)
        self.assertEqual(output.extra_fields["reward_extra_info"]["model_calls"], 2)
        self.assertEqual(output.extra_fields["reward_extra_info"]["tool_calls"], 1)

    def test_grpo_sh_rejects_bad_args_env_tampering_reuse_and_untrusted_models(self):
        # Invalid CLI argument forms and misplaced --run.
        for bad_args in (
            [],
            [str(self.root)],
            ["", str(self.model)],
            [str(self.root), ""],
            ["--run", str(self.root), str(self.model)],
            [str(self.root), "--run", str(self.model)],
            [str(self.root), str(self.model), "--unknown"],
            [str(self.root), str(self.model), "--run", "trainer.total_epochs=2"],
        ):
            with self.subTest(bad_args=bad_args):
                res = _run_grpo_sh(bad_args)
                self.assertNotEqual(res.returncode, 0)

        # Invalid GPUS / NODES values and indivisible topologies.
        for bad_env in (
            {"GPUS": "0"},
            {"GPUS": "-2"},
            {"GPUS": "abc"},
            {"GPUS": "3"},
            {"NODES": "0"},
            {"NODES": "1.5"},
        ):
            with self.subTest(bad_env=bad_env):
                res = _run_grpo_sh([str(self.root), str(self.model)], extra_env=bad_env)
                self.assertNotEqual(res.returncode, 0)

        with TemporaryDirectory() as tmp:
            base = Path(tmp)

            # Non-existent or symlinked DATA_DIR, and unsafe '$' in path.
            self.assertNotEqual(_run_grpo_sh([str(base / "missing"), str(self.model)]).returncode, 0)
            symlink_data = base / "data_link"
            symlink_data.symlink_to(self.root)
            self.assertNotEqual(_run_grpo_sh([str(symlink_data), str(self.model)]).returncode, 0)

            dollar_data = base / "data$unsafe"
            prepare(dollar_data, 16, 8, 17)
            self.assertNotEqual(_run_grpo_sh([str(dollar_data), str(self.model)]).returncode, 0)

            # Tampered loop.yaml and tampered validation.parquet.
            tampered_loop = base / "tampered_loop"
            prepare(tampered_loop, 16, 8, 17)
            with (tampered_loop / "loop.yaml").open("a", encoding="utf-8") as handle:
                handle.write("\n# tampered\n")
            res = _run_grpo_sh([str(tampered_loop), str(self.model)])
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("AgentLoop", res.stderr)

            tampered_val = base / "tampered_val"
            prepare(tampered_val, 16, 8, 17)
            rows = pq.read_table(tampered_val / "validation.parquet").to_pylist()
            rows[0]["extra_info"]["seed"] = 5000
            pq.write_table(pa.Table.from_pylist(rows), tampered_val / "validation.parquet")
            res = _run_grpo_sh([str(tampered_val), str(self.model)])
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("validation partition", res.stderr)

            # Output reuse refusal for run/, checkpoints/, and broken symlink.
            for existing_name, broken_link in (("run", False), ("checkpoints", False), ("run", True)):
                reused = base / f"reused_{existing_name}_{int(broken_link)}"
                prepare(reused, 16, 8, 17)
                target = reused / existing_name
                if broken_link:
                    target.symlink_to(base / "nonexistent_target")
                else:
                    target.mkdir()
                with self.subTest(reused=reused.name):
                    res = _run_grpo_sh([str(reused), str(self.model)])
                    self.assertNotEqual(res.returncode, 0)
                    self.assertIn("already in use", res.stderr)

            # Untrusted / remote / incomplete / symlinked / unsafe-path models.
            self.assertNotEqual(_run_grpo_sh([str(self.root), "Qwen/Qwen2.5-0.5B-Instruct"]).returncode, 0)

            empty_model = base / "empty_model"
            empty_model.mkdir()
            self.assertNotEqual(_run_grpo_sh([str(self.root), str(empty_model)]).returncode, 0)

            auto_map_model = base / "auto_map_model"
            _save_offline_model(auto_map_model, self.tokenizer)
            cfg_json = json.loads((auto_map_model / "config.json").read_text(encoding="utf-8"))
            cfg_json["auto_map"] = {"AutoModelForCausalLM": "modeling_custom.CustomModel"}
            (auto_map_model / "config.json").write_text(json.dumps(cfg_json), encoding="utf-8")
            res = _run_grpo_sh([str(self.root), str(auto_map_model)])
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("auto_map", res.stderr)

            for field, value, message in (
                ("is_encoder_decoder", True, "causal language model"),
                ("n_positions", 2048, "model context"),
                ("vocab_size", 3, "model vocabulary"),
            ):
                bad_model = base / field
                _save_offline_model(bad_model, self.tokenizer)
                config_path = bad_model / "config.json"
                settings = json.loads(config_path.read_text())
                settings[field] = value
                config_path.write_text(json.dumps(settings))
                result = _run_grpo_sh([str(self.root), str(bad_model)])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)

            bad_json_model = base / "bad_json_model"
            _save_offline_model(bad_json_model, self.tokenizer)
            (bad_json_model / "config.json").write_text("{not valid json", encoding="utf-8")
            self.assertNotEqual(_run_grpo_sh([str(self.root), str(bad_json_model)]).returncode, 0)

            symlink_model = base / "model_link"
            symlink_model.symlink_to(self.model)
            self.assertNotEqual(_run_grpo_sh([str(self.root), str(symlink_model)]).returncode, 0)

            dollar_model = base / "model$unsafe"
            _save_offline_model(dollar_model, self.tokenizer)
            self.assertNotEqual(_run_grpo_sh([str(self.root), str(dollar_model)]).returncode, 0)

            # --run mode refuses without starting GPU training or creating run/checkpoints.
            fresh = base / "fresh_run_guard"
            prepare(fresh, 16, 8, 17)
            no_ray = _run_grpo_sh(
                [str(fresh), str(self.model), "--run"],
                extra_env={"GPUS": "2", "NODES": "2", "CUDA_VISIBLE_DEVICES": ""},
            )
            self.assertNotEqual(no_ray.returncode, 0)
            self.assertIn("RAY_ADDRESS", no_ray.stderr)
            self.assertFalse((fresh / "run").exists())

            no_gpu = _run_grpo_sh(
                [str(fresh), str(self.model), "--run"],
                extra_env={"GPUS": "2", "NODES": "1", "CUDA_VISIBLE_DEVICES": ""},
            )
            self.assertNotEqual(no_gpu.returncode, 0)
            self.assertIn("vLLM", no_gpu.stderr)
            self.assertFalse((fresh / "run").exists())
            self.assertFalse((fresh / "checkpoints").exists())


if __name__ == "__main__":
    unittest.main()
