"""Offline train-extra tests. CPU by default, optional CUDA for the tiny Transformer."""

import asyncio
from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import hydra
from omegaconf import OmegaConf
import pyarrow as pa
import pyarrow.parquet as pq
from tokenizers import Tokenizer, decoders, models, pre_tokenizers
import torch
from transformers import GPT2Config, GPT2LMHeadModel, PreTrainedTokenizerFast
import verl
from verl.experimental.agent_loop.agent_loop import AgentLoopBase, DictConfigWrap
from verl.utils.config import validate_config
from verl.utils.dataset.rl_dataset import RLHFDataset
from verl.workers.rollout.replica import TokenOutput

from labdojo.evalkit.task import canonical
from labdojo.train.adapters.recipe import launch, prepare
from labdojo.train.adapters.verl_grpo import grpo_loss
from labdojo.train.demo import FitConfig, fit
from labdojo.train.dispatch import INSPECT, features
from labdojo.train.env import EpisodeSpec, TrainEnv


def _tokenizer():
    chars = sorted(pre_tokenizers.ByteLevel.alphabet())
    engine = Tokenizer(models.BPE(vocab={c: i for i, c in enumerate(chars)}, merges=[]))
    engine.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    engine.decoder = decoders.ByteLevel()
    tokenizer = PreTrainedTokenizerFast(tokenizer_object=engine, eos_token="<eos>", pad_token="<pad>")
    tokenizer.chat_template = (
        "{% for m in messages %}{{m.role + '\\n' + m.content + eos_token + '\\n'}}{% endfor %}"
        "{% if add_generation_prompt %}{{'assistant\\n'}}{% endif %}"
    )
    return tokenizer


class LocalServer:
    """Controlled completions. Everything after generation uses the installed verl implementation."""

    def __init__(self, tokenizer, replies, *, stop="completed"):
        self.tokenizer, self.replies, self.stop = tokenizer, iter(replies), stop
        self.inputs = []
        self.generated = []

    async def generate(self, *, request_id, prompt_ids, sampling_params, priority):
        self.inputs.append(self.tokenizer.decode(prompt_ids))
        cap = sampling_params.pop("max_tokens")
        tokens = self.tokenizer.encode(next(self.replies) + "<eos>", add_special_tokens=False)
        if len(tokens) > cap:
            raise AssertionError("test exceeds the token cap")
        self.generated.extend(tokens)
        return TokenOutput(token_ids=tokens, stop_reason=self.stop,
                           log_probs=[-0.125] * len(tokens) if sampling_params.get("logprobs") else None)


class TinyPolicy:
    """Use a local causal transformer with a fixed inspect step and two legal continuation tokens."""

    def __init__(self, device="cpu"):
        self.tokenizer = _tokenizer()
        self.actions = [canonical({"submit": {"route": r}}) for r in ("A", "B")]
        self.tokenizer.add_tokens(self.actions)
        self.ids = self.tokenizer.convert_tokens_to_ids(self.actions)
        config = GPT2Config(
            vocab_size=len(self.tokenizer), n_positions=2048, n_layer=1, n_head=1, n_embd=16,
            bos_token_id=self.tokenizer.bos_token_id, eos_token_id=self.tokenizer.eos_token_id,
            pad_token_id=self.tokenizer.pad_token_id, use_cache=False,
        )
        self.model = GPT2LMHeadModel(config).eval().to(device)
        self.generator = torch.Generator().manual_seed(73)
        self.scores = []

    async def generate(self, *, request_id, prompt_ids, sampling_params, priority):
        eos = self.tokenizer.eos_token_id
        if '"routes":' not in self.tokenizer.decode(prompt_ids):
            tokens = self.tokenizer.encode(canonical(INSPECT), add_special_tokens=False) + [eos]
            return TokenOutput(token_ids=tokens, log_probs=[0.0] * len(tokens))
        inputs = torch.tensor([prompt_ids], device=self.model.device)
        logits = self.model(input_ids=inputs).logits[0, -1, self.ids]
        choice = torch.multinomial(logits.detach().softmax(0).cpu(), 1, generator=self.generator).item()
        score = logits.log_softmax(0)[choice]
        self.scores.append(score)
        return TokenOutput(token_ids=[self.ids[choice], eos], log_probs=[score.detach().item(), 0.0])


class VerlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name) / "local recipe"
        cls.model = Path(tmp.name) / "chat model"
        prepare(cls.root, 16, 8, 17)
        cmd = launch(cls.root, cls.model, 4, 2)
        assert cmd["executed"] is False
        with hydra.initialize_config_dir(config_dir=str(Path(verl.__file__).parent / "trainer/config"),
                                         version_base=None):
            cls.config = hydra.compose(config_name="ppo_trainer", overrides=cmd["argv"][3:])
        cls.tokenizer = _tokenizer()
        cls.dataset = RLHFDataset(cls.config.data.train_files, cls.tokenizer, cls.config.data)

    def test_real_recipe(self):
        from verl.trainer.ppo.v1 import AgentLoopManagerTQ

        self.assertTrue(callable(AgentLoopManagerTQ))
        validate_config(self.config, use_reference_policy=False, use_critic=False)
        self.assertEqual(self.config.algorithm.adv_estimator, "grpo")
        self.assertEqual(self.config.actor_rollout_ref.rollout.n, 4)
        self.assertEqual(self.config.trainer.nnodes * self.config.trainer.n_gpus_per_node, 8)
        self.assertEqual(len(self.dataset), 16)
        self.assertEqual(self.dataset[0]["agent_name"], "labdojo")
        self.assertNotIn("answer", self.dataset[0]["extra_info"])
        self.assertNotIn("reward_model", self.dataset[0])
        self.assertEqual(len({self.dataset[i]["extra_info"]["seed"] for i in range(16)}), 16)

    def test_tampered_dataset_and_loop_are_refused(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "other"
            prepare(root, 8, 4)
            with (root / "loop.yaml").open("a") as stream:
                stream.write("\n# tamper\n")
            with self.assertRaisesRegex(ValueError, "AgentLoop"):
                launch(root, self.model, 1, 1)
            (root / "loop.yaml").write_bytes((self.root / "loop.yaml").read_bytes())
            rows = pq.read_table(root / "validation.parquet").to_pylist()
            rows[0]["extra_info"]["seed"] = 5000
            pq.write_table(pa.Table.from_pylist(rows), root / "validation.parquet")
            with self.assertRaisesRegex(ValueError, "validation partition"):
                launch(root, self.model, 1, 1)
        with self.assertRaises(ValueError):
            launch(self.root, self.model, 3, 1)
        with self.assertRaisesRegex(ValueError, "local text chat model"):
            launch(self.root, self.model, 1, 1, execute=True)

    async def _dialogue(self, sample, replies, logprobs=True, limit=1024, stop="completed"):
        server = LocalServer(self.tokenizer, replies, stop=stop)
        config = deepcopy(self.config)
        config.data.max_response_length = limit
        loop_cfg = OmegaConf.load(config.actor_rollout_ref.rollout.agent.agent_loop_config_path)[0]
        loop = hydra.utils.instantiate(
            loop_cfg, trainer_config=DictConfigWrap(config), server_manager=server,
            tokenizer=self.tokenizer, processor=None, dataset_cls=RLHFDataset,
            data_config=DictConfigWrap(config.data), hf_model_type=None,
        )
        self.assertIsInstance(loop, AgentLoopBase)
        params = {"logprobs": logprobs}
        output = await loop.run(params, **sample)
        self.assertEqual(params, {"logprobs": logprobs})
        self.assertEqual([token for token, mask in zip(output.response_ids, output.response_mask, strict=True) if mask],
                         server.generated)
        self.assertEqual(output.response_mask[-1], 1)
        self.assertLessEqual(len(output.response_ids), limit)
        if logprobs:
            self.assertEqual(output.response_logprobs, [-0.125 * x for x in output.response_mask])
        else:
            self.assertIsNone(output.response_logprobs)
        batch = output.as_dict()
        self.assertEqual(batch["rm_scores"].sum().item(), output.reward_score)
        self.assertEqual(batch["rm_scores"][-1].item(), output.reward_score)
        return server.inputs, output

    def test_two_turn_mask_and_refusal(self):
        sample = self.dataset[0]
        env = TrainEnv()
        env.reset(EpisodeSpec("dispatch", sample["extra_info"]["seed"]))
        a, b = features(env.step(INSPECT).view)
        env.close()
        routes = ("A", "B") if sum(a) < sum(b) else ("B", "A")
        correct, wrong = [canonical({"submit": {"route": route}}) for route in routes]
        inspect = canonical(INSPECT)
        inputs, output = asyncio.run(self._dialogue(sample, [inspect, correct]))
        self.assertEqual(output.reward_score, 1)
        self.assertIn(0, output.response_mask)
        self.assertNotIn('"routes":', inputs[0])
        self.assertIn('"routes":', inputs[1])
        self.assertNotIn("expected_route", inputs[1])
        self.assertNotIn('"seed"', inputs[1])
        self.assertEqual(output.extra_fields["reward_extra_info"]["model_calls"], 2)
        self.assertEqual(asyncio.run(self._dialogue(sample, [inspect, wrong], False))[1].reward_score, 0)
        self.assertEqual(asyncio.run(self._dialogue(sample, [correct]))[1].reward_score, 0)
        inputs, output = asyncio.run(self._dialogue(sample, ["bad JSON", inspect, correct]))
        self.assertIn("invalid_decision", inputs[1])
        self.assertEqual(output.reward_score, 1)
        self.assertEqual(asyncio.run(self._dialogue(sample, [inspect], limit=64))[1].reward_score, 0)
        self.assertEqual(asyncio.run(self._dialogue(sample, [inspect] * 4, stop="length"))[1].reward_score, 0)

    def test_reject_foreign_prompts_and_outages(self):
        sample = self.dataset[0]
        sample["raw_prompt"][0]["content"] += "\nirrelevant"
        with self.assertRaisesRegex(ValueError, "prompt differs"):
            asyncio.run(self._dialogue(sample, []))
        sample = self.dataset[1]
        sample["extra_info"]["seed"] = 5000
        with self.assertRaisesRegex(ValueError, "dev seed"):
            asyncio.run(self._dialogue(sample, []))
        with self.assertRaisesRegex(RuntimeError, "generation aborted"):
            asyncio.run(self._dialogue(self.dataset[2], ["bad"], stop="aborted"))

    def test_loss_and_optimizer(self):
        lp = torch.tensor([[-1.0], [-1.0], [-1.0], [-1.0]], requires_grad=True)
        reward = torch.tensor([[0.0], [1.0], [1.0], [1.0]])
        with self.assertRaisesRegex(ValueError, "complete rollout"):
            grpo_loss(lp, lp.detach(), reward, ["a", "a", "a", "b"], 2)
        loss = grpo_loss(lp, lp.detach(), reward, ["a", "a", "b", "b"], 2)
        loss.backward()
        self.assertGreater(lp.grad[0].item(), 0)
        self.assertLess(lp.grad[1].item(), 0)
        self.assertEqual(lp.grad[2:].abs().sum().item(), 0)
        with TemporaryDirectory() as tmp:
            result = fit(FitConfig(steps=2, train_size=16, validation_size=8), Path(tmp) / "fit")
            self.assertNotEqual(result["before_sha256"], result["after_sha256"])
            self.assertEqual(result["train_rollouts"], 64)
            self.assertEqual(result["reference"]["passed"], 8)
            self.assertEqual(result["device"], "cpu")
            self.assertIsNone(result["rank_agreement"])
            self.assertTrue((Path(tmp) / "fit/policy.safetensors").is_file())

    def test_explicit_cuda_never_falls_back(self):
        with self.assertRaisesRegex(ValueError, "device"):
            FitConfig(device="cud").validate(1)
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {"WORLD_SIZE": "1", "LOCAL_RANK": "2"}):
            out = Path(tmp) / "fit"
            with patch.object(torch.cuda, "is_available", return_value=False):
                with self.assertRaisesRegex(RuntimeError, "CUDA device"):
                    fit(FitConfig(device="cuda"), out)
            with patch.object(torch.cuda, "is_available", return_value=True), \
                    patch.object(torch.cuda, "device_count", return_value=2):
                with self.assertRaisesRegex(ValueError, "LOCAL_RANK"):
                    fit(FitConfig(device="cuda"), out)
            self.assertFalse(out.exists())

    def test_causal_policy_updates_through_agent_loop(self):
        # Exercise a real language-model gradient without downloading model weights.
        torch.manual_seed(23)
        device = "cuda" if os.environ.get("LABDOJO_TRAIN_TEST_CUDA") == "1" else "cpu"
        if device == "cuda":
            torch.cuda.set_per_process_memory_fraction(0.02, 0)
        server = TinyPolicy(device)
        sample = self.dataset[0]

        async def group():
            cfg = OmegaConf.load(self.config.actor_rollout_ref.rollout.agent.agent_loop_config_path)[0]
            loop = hydra.utils.instantiate(
                cfg, trainer_config=DictConfigWrap(self.config), server_manager=server,
                tokenizer=server.tokenizer, processor=None, dataset_cls=RLHFDataset,
                data_config=DictConfigWrap(self.config.data),
            )
            return [await loop.run({"logprobs": True}, **sample) for _ in range(8)]

        outputs = asyncio.run(group())
        rewards = torch.tensor([[o.reward_score] for o in outputs], device=device)
        self.assertEqual(set(rewards.flatten().tolist()), {0.0, 1.0})
        logp = torch.stack(server.scores)[:, None]
        previous = torch.tensor([[o.response_logprobs[-2]] for o in outputs], device=device)
        self.assertTrue(torch.equal(previous, logp.detach()))
        self.assertTrue(all(o.response_mask[-2] and o.response_ids[-2] in server.ids for o in outputs))
        before = server.model.get_input_embeddings().weight.detach()[server.ids].clone()
        optimizer = torch.optim.AdamW(server.model.parameters(), lr=0.001, weight_decay=0)
        loss = grpo_loss(logp, previous, rewards, ["scenario"] * 8, 8)
        optimizer.zero_grad(set_to_none=True)
        loss.backward()
        grad = server.model.get_input_embeddings().weight.grad[server.ids]
        self.assertEqual(grad.device.type, device)
        self.assertTrue(0 < grad.norm().item() < float("inf"))
        optimizer.step()
        self.assertFalse(torch.equal(before, server.model.get_input_embeddings().weight.detach()[server.ids]))


if __name__ == "__main__":
    unittest.main()
