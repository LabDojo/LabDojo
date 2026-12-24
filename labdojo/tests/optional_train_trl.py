"""Offline CPU checks for the native TRL dispatch environment."""

import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from examples.trl.grpo import build_trainer
from labdojo.evalkit.task import canonical
from labdojo.train.adapters.trl_env import LabDojoEnv, dispatch_rows
from labdojo.train.dispatch import dispatch_split
from labdojo.train.rewards import verify_reward


def _routes(result):
    routes = result["observation"]["routes"]
    ordered = sorted(routes, key=lambda name: sum(routes[name].values()))
    return routes, ordered


def _tool_call(name, **arguments):
    return "<tool_call>\n" + canonical({"name": name, "arguments": arguments}) + "\n</tool_call>"


def _tiny_policy():
    from tokenizers import Tokenizer, decoders, models, pre_tokenizers
    from transformers import GPT2Config, GPT2LMHeadModel, PreTrainedTokenizerFast
    from trl.chat_template_utils import qwen3_chat_template

    chars = sorted(pre_tokenizers.ByteLevel.alphabet())
    engine = Tokenizer(models.BPE(vocab={char: i for i, char in enumerate(chars)}, merges=[]))
    engine.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    engine.decoder = decoders.ByteLevel()
    tokenizer = PreTrainedTokenizerFast(
        tokenizer_object=engine, bos_token="<|im_start|>", eos_token="<|im_end|>", pad_token="<pad>",
        chat_template=qwen3_chat_template,
    )
    model = GPT2LMHeadModel(GPT2Config(
        vocab_size=len(tokenizer), n_positions=4096, n_layer=1, n_head=1, n_embd=16,
        bos_token_id=tokenizer.bos_token_id, eos_token_id=tokenizer.eos_token_id,
        pad_token_id=tokenizer.pad_token_id,
    ))
    return model, tokenizer


class DispatchEnvironmentTests(unittest.TestCase):
    def test_split_selects_host_rows_without_putting_the_seed_in_the_prompt(self):
        source = dispatch_split(4, 3, seed=19)
        rows = dispatch_rows(4, 3, seed=19)
        for name, expected in (("train", source.train), ("validation", source.validation)):
            self.assertEqual([row["dispatch_seed"] for row in rows[name]], expected)
            for row in rows[name]:
                self.assertEqual(row.keys(), {"prompt", "dispatch_seed"})
                self.assertEqual(row["prompt"], rows["train"][0]["prompt"])
                self.assertEqual(row["prompt"][0].keys(), {"role", "content"})
        env = LabDojoEnv()
        env.reset(**rows["train"][0])
        env.inspect()
        with self.assertRaisesRegex(ValueError, "prompt differs"):
            env.reset(prompt=[{"role": "user", "content": "changed"}], dispatch_seed=source.train[0])
        with self.assertRaisesRegex(ValueError, "reset the dispatch"):
            env.get_reward()
        with self.assertRaisesRegex(ValueError, "dev seed"):
            env.reset(prompt=rows["train"][0]["prompt"], dispatch_seed=1000)

    def test_public_tools_seal_replay_and_reset(self):
        first, second = dispatch_rows(2, 1)["train"]
        env = LabDojoEnv()
        initial = env.reset(**first)
        self.assertEqual(set(json.loads(initial.split("Initial limits: ")[1])), {"inspect_time_s", "remaining"})
        refusal = json.loads(env.submit("synthetic invalid route"))
        self.assertEqual(refusal["error"], "invalid_decision")
        self.assertNotIn("synthetic invalid route", canonical(refusal))
        observed = json.loads(env.inspect())
        self.assertEqual(observed.keys(), {"ok", "done", "remaining", "observation"})
        self.assertEqual(observed["remaining"], {"actions": 1, "reads": 1, "time_s": 2})
        routes, (correct, wrong) = _routes(observed)
        accepted = json.loads(env.submit(correct))
        self.assertEqual(accepted.keys(), {"ok", "done", "remaining"})
        self.assertTrue(accepted["done"])
        self.assertEqual(json.loads(env.submit(wrong)), {"ok": False, "done": True, "error": "episode_closed"})
        with patch("labdojo.train.adapters.trl_env.verify_reward", wraps=verify_reward) as verifier:
            self.assertEqual(env.get_reward(), 1.0)
            self.assertEqual(env.get_reward(), 1.0)
        self.assertEqual(verifier.call_count, 2)
        record, spec = verifier.call_args.args
        self.assertEqual(spec.seed, first["dispatch_seed"])
        self.assertEqual(len(record["training"]["turns"]), 3)
        self.assertEqual(record["training"]["turns"][0]["receipt"]["error"], "invalid_decision")

        self.assertEqual(env.reset(**first), initial)
        self.assertEqual(json.loads(env.submit(correct))["done"], True)
        self.assertEqual(env.get_reward(), 0.0)
        self.assertEqual(env.reset(**second), initial)
        self.assertNotEqual(_routes(json.loads(env.inspect()))[0], routes)
        self.assertEqual(env.get_reward(), 0.0)
        self.assertEqual(json.loads(env.inspect())["error"], "episode_closed")

    def test_read_and_turn_budgets(self):
        env = LabDojoEnv()
        env.reset(**dispatch_rows(1, 1)["train"][0])
        self.assertTrue(json.loads(env.inspect())["ok"])
        self.assertTrue(json.loads(env.inspect())["ok"])
        rejected = json.loads(env.inspect())
        self.assertEqual((rejected["error"], rejected["resource"]), ("budget", "actions"))
        self.assertNotIn("observation", rejected)
        self.assertFalse(rejected["done"])
        self.assertTrue(json.loads(env.submit("invalid"))["done"])
        self.assertEqual(json.loads(env.submit("A"))["error"], "episode_closed")
        self.assertEqual(env.get_reward(), 0.0)


class NativeTRLTests(unittest.TestCase):
    def test_grpo_uses_the_verified_split_and_refuses_overrides(self):
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO
        from pathlib import Path

        from examples.trl.grpo import main
        from labdojo.train.demonstrations import DataPlan, generate

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            model, tokenizer = _tiny_policy()
            model.save_pretrained(root / "model")
            tokenizer.save_pretrained(root / "model")
            plan = DataPlan(3, 2, 47)
            pin = generate(root / "source", plan, strategies=["total_time"])["manifest_sha256"]
            args = ["--source", str(root / "source"), "--model", str(root / "model"),
                    "--output", str(root / "output"), "--expected", pin]
            with patch("examples.trl.grpo.dispatch_rows", wraps=dispatch_rows) as rows, redirect_stdout(StringIO()):
                main(args)
                rows.assert_called_once_with(3, 2, seed=47)
            for option, error in ((["--seed", "17"], "original split"), (["--expected", "bad"], "mismatch")):
                stream = StringIO()
                with redirect_stderr(stream), self.assertRaises(SystemExit) as thrown:
                    main(args + option)
                self.assertEqual(thrown.exception.code, 2)
                self.assertIn(error, stream.getvalue())
            self.assertFalse((root / "output").exists())

    def test_insufficient_context_is_rejected_before_sampling(self):
        model, tokenizer = _tiny_policy()
        with TemporaryDirectory() as out, self.assertRaisesRegex(ValueError, "model context"):
            build_trainer(model, tokenizer, output_dir=out, train_size=1, validation_size=1,
                          max_completion_length=3996)

    def test_native_tool_loop_and_one_cpu_update(self):
        import torch
        from trl import GRPOTrainer

        model, tokenizer = _tiny_policy()
        with TemporaryDirectory() as out:
            trainer = build_trainer(model, tokenizer, output_dir=out, train_size=1, validation_size=1)
            self.assertIsInstance(trainer, GRPOTrainer)
            self.assertEqual(trainer.accelerator.device.type, "cpu")
            self.assertEqual(trainer.max_tool_calling_iterations, 4)
            self.assertEqual({tool.__name__ for tool in trainer.tools}, {"inspect", "submit"})
            self.assertEqual(set(trainer.train_dataset.column_names), {"prompt", "dispatch_seed"})

            expected = LabDojoEnv()
            expected.reset(**trainer.train_dataset[0])
            observation = json.loads(expected.inspect())
            _, (correct, wrong) = _routes(observation)
            replies = iter([
                [_tool_call("get_reward") + "\n" + _tool_call("inspect"), _tool_call("inspect")],
                [_tool_call("submit", route=correct), _tool_call("submit", route=wrong)],
                [_tool_call("submit", route=wrong), "Done."],
                ["Done."],
            ])
            rendered = []

            def generate(input_ids, **kwargs):
                # Only token generation is controlled. TRL parses and executes every tool call.
                prompts = tokenizer.batch_decode(input_ids)
                rendered.append(prompts)
                completions = [
                    tokenizer.encode(reply + tokenizer.eos_token, add_special_tokens=False)
                    for reply in next(replies)
                ]
                self.assertEqual(len(prompts), len(completions))
                length = max(map(len, completions))
                padded = [ids + [tokenizer.pad_token_id] * (length - len(ids)) for ids in completions]
                return torch.cat([input_ids, input_ids.new_tensor(padded)], dim=1)

            before = model.transformer.wte.weight.detach().clone()
            with patch.object(model, "generate", side_effect=generate):
                result = trainer.train()
            self.assertEqual(result.global_step, 1)
            self.assertFalse(torch.equal(before, model.transformer.wte.weight.detach()))
            self.assertEqual(list(trainer._logs["rewards"]["LabDojoEnv"]), [1.0, 0.0])
            self.assertEqual(len(rendered), 4)
            self.assertEqual(rendered[0][0], rendered[0][1])
            self.assertNotIn('"observation":', rendered[0][0])
            for prompt in rendered[1]:
                self.assertIn(canonical(observation), prompt)
            self.assertIn("Tool get_reward not found.", rendered[1][0])
            for prompt in rendered[2]:
                self.assertIn('"done":true', prompt)
            self.assertIn('"error":"episode_closed"', rendered[3][0])
            for prompts in rendered:
                for prompt in prompts:
                    for private_key in ('"dispatch_seed"', '"expected_route"', '"journal"', '"state_sha256"'):
                        self.assertNotIn(private_key, prompt)


if __name__ == "__main__":
    unittest.main()
