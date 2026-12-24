"""Validation checks for deterministic GRPO rollout group sampling."""

from dataclasses import FrozenInstanceError, asdict, fields, is_dataclass
import json
import os
from pathlib import Path
import pickle
import random
import subprocess
import sys
import unittest

from labdojo.simulator import theta
from labdojo.train.sampler import (
    ALLOWED_SPLITS,
    MIN_GROUP_SIZE,
    SUPPORTED_TASKS,
    RolloutSpec,
    assert_disjoint,
    sample_groups,
)

EXPECTED_TASKS = ("balance", "queue", "reader", "colorimeter", "dispatch")
EXPECTED_FIELDS = ("task", "seed", "group_id", "rollout_id", "policy_seed", "policy_version")


class TrainSamplerValidationTest(unittest.TestCase):
    def test_supported_tasks_and_group_structure(self):
        self.assertEqual(SUPPORTED_TASKS, EXPECTED_TASKS)
        self.assertEqual(ALLOWED_SPLITS, ("dev", "public"))
        self.assertEqual(MIN_GROUP_SIZE, 2)

        dev_batch = (0, 42, 999, 5000, 5099)
        for task in EXPECTED_TASKS:
            rollouts = sample_groups(dev_batch, task=task, group_size=4)
            self.assertIsInstance(rollouts, list)
            self.assertEqual(len(rollouts), len(dev_batch) * 4)

            all_group_ids = set()
            all_rollout_ids = set()
            for idx, env_seed in enumerate(dev_batch):
                chunk = rollouts[idx * 4 : (idx + 1) * 4]
                self.assertEqual({item.task for item in chunk}, {task})
                self.assertEqual({item.seed for item in chunk}, {env_seed})
                self.assertEqual({item.policy_version for item in chunk}, {"v1"})

                group_ids = {item.group_id for item in chunk}
                self.assertEqual(len(group_ids), 1)
                all_group_ids.update(group_ids)

                rollout_ids = [item.rollout_id for item in chunk]
                policy_seeds = [item.policy_seed for item in chunk]
                self.assertEqual(len(set(rollout_ids)), 4)
                self.assertEqual(len(set(policy_seeds)), 4)
                all_rollout_ids.update(rollout_ids)

                for item in chunk:
                    self.assertIsInstance(item, RolloutSpec)
                    self.assertTrue(is_dataclass(item))
                    self.assertEqual(tuple(f.name for f in fields(item)), EXPECTED_FIELDS)
                    self.assertIsInstance(item.policy_seed, int)
                    self.assertNotIsInstance(item.policy_seed, bool)
                    self.assertGreaterEqual(item.policy_seed, 0)

            self.assertEqual(len(all_group_ids), len(dev_batch))
            self.assertEqual(len(all_rollout_ids), len(dev_batch) * 4)

    def test_explicit_public_split_and_iterable_inputs(self):
        public_boundaries = (1000, 4999, 5100, 9999, 10200, 2**31 - 1, 2**53)
        for s in public_boundaries:
            self.assertEqual(theta.split_of(s), "public")

        from_gen = sample_groups(
            (s for s in public_boundaries),
            task="dispatch",
            group_size=3,
            sampling_seed=7,
            policy_version="v2",
            split="public",
        )
        from_list = sample_groups(
            list(public_boundaries),
            task="dispatch",
            group_size=3,
            sampling_seed=7,
            policy_version="v2",
            split="public",
        )
        self.assertEqual(from_gen, from_list)
        self.assertEqual(len(from_gen), len(public_boundaries) * 3)

    def test_frozen_and_picklable_all_protocols(self):
        rollouts = sample_groups([0, 1], task="colorimeter", group_size=2, sampling_seed=3, policy_version="v1.2")
        sample = rollouts[0]
        with self.assertRaises(FrozenInstanceError):
            sample.policy_seed = 999  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            sample.group_id = "mutated"  # type: ignore[misc]

        for protocol in range(pickle.HIGHEST_PROTOCOL + 1):
            restored = pickle.loads(pickle.dumps(rollouts, protocol=protocol))
            self.assertEqual(restored, rollouts)
            self.assertEqual(hash(tuple(restored)), hash(tuple(rollouts)))

    def test_cross_process_stability_and_no_global_rng_side_effects(self):
        random.seed(1234567)
        before_state = random.getstate()
        expected = sample_groups(
            [0, 17, 5005],
            task="reader",
            group_size=3,
            sampling_seed=11,
            policy_version="policy-2026.1",
            split="dev",
        )
        after_state = random.getstate()
        self.assertEqual(before_state, after_state)

        script = (
            "import json, pickle, random; "
            "from dataclasses import asdict; "
            "from labdojo.train.sampler import sample_groups; "
            "random.seed(999); before = random.getstate(); "
            "items = sample_groups([0, 17, 5005], task='reader', group_size=3, "
            "sampling_seed=11, policy_version='policy-2026.1', split='dev'); "
            "assert random.getstate() == before; "
            "assert pickle.loads(pickle.dumps(items)) == items; "
            "print(json.dumps([asdict(x) for x in items], sort_keys=True))"
        )
        expected_json = json.dumps([asdict(x) for x in expected], sort_keys=True)
        repo_root = str(Path(__file__).resolve().parents[2])
        outputs = []
        for hash_seed in ("1", "424242", "987654321"):
            env = dict(os.environ)
            env["PYTHONHASHSEED"] = hash_seed
            proc = subprocess.run(
                [sys.executable, "-B", "-c", script],
                cwd=repo_root,
                check=True,
                capture_output=True,
                text=True,
                env=env,
            )
            outputs.append(proc.stdout.strip())
        self.assertEqual(len(set(outputs)), 1)
        self.assertEqual(outputs[0], expected_json)

    def test_different_groups_retries_versions_tasks_and_group_sizes(self):
        base = sample_groups([5, 6], task="queue", group_size=2, sampling_seed=0, policy_version="v1")
        reordered = sample_groups([6, 5], task="queue", group_size=2, sampling_seed=0, policy_version="v1")
        # Per-seed group identity is stable regardless of seed ordering in the input batch.
        self.assertEqual(
            [x for x in base if x.seed == 5],
            [x for x in reordered if x.seed == 5],
        )
        self.assertEqual(
            [x for x in base if x.seed == 6],
            [x for x in reordered if x.seed == 6],
        )

        # Retry with a different sampling_seed changes group_id, rollout_id, and policy_seed.
        retry = sample_groups([5, 6], task="queue", group_size=2, sampling_seed=1, policy_version="v1")
        # Different policy_version changes group_id, rollout_id, and policy_seed.
        new_version = sample_groups([5, 6], task="queue", group_size=2, sampling_seed=0, policy_version="v2")
        # Different task changes group_id, rollout_id, and policy_seed.
        other_task = sample_groups([5, 6], task="balance", group_size=2, sampling_seed=0, policy_version="v1")
        # Different group_size changes group_id, rollout_id, and policy_seed even for shared rollout indices.
        bigger_group = sample_groups([5, 6], task="queue", group_size=4, sampling_seed=0, policy_version="v1")

        variants = (base, retry, new_version, other_task, bigger_group)
        for i in range(len(variants)):
            for j in range(i + 1, len(variants)):
                left, right = variants[i], variants[j]
                self.assertTrue({x.group_id for x in left}.isdisjoint({x.group_id for x in right}))
                self.assertTrue({x.rollout_id for x in left}.isdisjoint({x.rollout_id for x in right}))
                self.assertTrue({x.policy_seed for x in left}.isdisjoint({x.policy_seed for x in right}))

    def test_rejects_illegal_splits_and_mismatched_partitions(self):
        # Illegal split arguments.
        for bad_split in ("holdout", "eval", "", "DEV", "dev ", " public", None, True, False, 0, 1):
            with self.subTest(bad_split=bad_split):
                with self.assertRaises(ValueError):
                    sample_groups([0], task="balance", group_size=2, split=bad_split)  # type: ignore[arg-type]

        # Holdout and eval seeds are always rejected under both dev and public.
        forbidden_seeds = (10000, 10050, 10199, 2**31, 2**31 + 17, 2**53 - 1)
        for split in ("dev", "public"):
            for bad_seed in forbidden_seeds:
                with self.subTest(split=split, bad_seed=bad_seed):
                    with self.assertRaises(ValueError):
                        sample_groups([bad_seed], task="queue", group_size=2, split=split)

        # Mismatched partition: public seeds under default/explicit dev.
        for public_seed in (1000, 4999, 5100, 10200, 11000):
            with self.subTest(public_seed=public_seed):
                with self.assertRaises(ValueError):
                    sample_groups([public_seed], task="reader", group_size=2)
                with self.assertRaises(ValueError):
                    sample_groups([public_seed], task="reader", group_size=2, split="dev")

        # Mismatched partition: dev seeds under explicit public.
        for dev_seed in (0, 1, 999, 5000, 5099):
            with self.subTest(dev_seed=dev_seed):
                with self.assertRaises(ValueError):
                    sample_groups([dev_seed], task="reader", group_size=2, split="public")

        # Mixed valid/wrong-partition batches must be rejected.
        with self.assertRaises(ValueError):
            sample_groups([0, 1000], task="balance", group_size=2, split="dev")
        with self.assertRaises(ValueError):
            sample_groups([1000, 0], task="balance", group_size=2, split="public")

    def test_rejects_duplicates_booleans_and_invalid_values(self):
        # Duplicate seeds.
        with self.assertRaises(ValueError):
            sample_groups([1, 1], task="balance", group_size=2)
        with self.assertRaises(ValueError):
            sample_groups([0, 5, 0], task="queue", group_size=2)
        with self.assertRaises(ValueError):
            sample_groups([1000, 1001, 1000], task="dispatch", group_size=2, split="public")

        # Booleans and invalid seed items or containers.
        bad_seed_inputs = (
            [],
            (),
            range(0),
            [True],
            [False],
            [0, True],
            [-1],
            [1.0],
            ["1"],
            [None],
            "01",
            b"\x00\x01",
            {0: "a"},
            42,
            None,
        )
        for bad_seeds in bad_seed_inputs:
            with self.subTest(bad_seeds=bad_seeds):
                with self.assertRaises(ValueError):
                    sample_groups(bad_seeds, task="balance", group_size=2)  # type: ignore[arg-type]

        # Invalid group_size (< 2, bool, non-int).
        for bad_group_size in (True, False, -2, 0, 1, 2.0, "2", None):
            with self.subTest(bad_group_size=bad_group_size):
                with self.assertRaises(ValueError):
                    sample_groups([0], task="balance", group_size=bad_group_size)  # type: ignore[arg-type]

        # Invalid task.
        for bad_task in ("unknown", "", " balance", "balance ", "BALANCE", None, 1, True):
            with self.subTest(bad_task=bad_task):
                with self.assertRaises(ValueError):
                    sample_groups([0], task=bad_task, group_size=2)  # type: ignore[arg-type]

        # Invalid sampling_seed.
        for bad_sampling_seed in (True, False, -1, 0.5, "0", None):
            with self.subTest(bad_sampling_seed=bad_sampling_seed):
                with self.assertRaises(ValueError):
                    sample_groups(
                        [0],
                        task="balance",
                        group_size=2,
                        sampling_seed=bad_sampling_seed,  # type: ignore[arg-type]
                    )

        # Invalid policy_version.
        for bad_version in ("", "   ", " v1", "v1 ", "v1\n", "v1\x00", None, 1, True):
            with self.subTest(bad_version=bad_version):
                with self.assertRaises(ValueError):
                    sample_groups(
                        [0],
                        task="balance",
                        group_size=2,
                        policy_version=bad_version,  # type: ignore[arg-type]
                    )

    def test_assert_disjoint_checks_task_and_seed_not_only_group_id(self):
        # Disjoint seeds within same task.
        train_q = sample_groups([0, 1, 2], task="queue", group_size=2)
        val_q = sample_groups([3, 4], task="queue", group_size=2)
        assert_disjoint(train_q, val_q)

        # Same seeds across different tasks are disjoint by (task, seed).
        val_b_same_seeds = sample_groups([0, 1, 2], task="balance", group_size=2)
        assert_disjoint(train_q, val_b_same_seeds)

        # Multi-task batches with cross-swapped seeds are disjoint by (task, seed).
        multi_train = (
            sample_groups([0, 1], task="balance", group_size=2)
            + sample_groups([10, 11], task="dispatch", group_size=2)
        )
        multi_val = (
            sample_groups([10, 11], task="balance", group_size=2)
            + sample_groups([0, 1], task="dispatch", group_size=2)
        )
        assert_disjoint(multi_train, multi_val)

        # Empty sides and generator inputs are accepted.
        assert_disjoint([], val_q)
        assert_disjoint((x for x in train_q), (x for x in val_q))

        # Overlap on (task, seed) MUST fail even when group_id, rollout_id, policy_seed,
        # sampling_seed, policy_version, and group_size are all completely different.
        train_overlap = sample_groups([0, 1], task="reader", group_size=2, sampling_seed=0, policy_version="v1")
        val_overlap = sample_groups([1, 2], task="reader", group_size=5, sampling_seed=99, policy_version="v9")
        self.assertTrue({x.group_id for x in train_overlap}.isdisjoint({x.group_id for x in val_overlap}))
        self.assertTrue({x.rollout_id for x in train_overlap}.isdisjoint({x.rollout_id for x in val_overlap}))
        with self.assertRaisesRegex(ValueError, r"reader.*1"):
            assert_disjoint(train_overlap, val_overlap)

        # Overlap hidden inside a multi-task batch must also fail.
        bad_multi_val = multi_val + sample_groups([11], task="dispatch", group_size=3, sampling_seed=8, policy_version="v3")
        with self.assertRaisesRegex(ValueError, r"dispatch.*11"):
            assert_disjoint(multi_train, bad_multi_val)

        # Malformed inputs to assert_disjoint must raise ValueError.
        for bad_side in (None, "queue", b"queue", {"task": "queue", "seed": 0}, [object()], [{"task": "queue", "seed": True}], [{"task": "", "seed": 0}], [{"task": "queue", "seed": -1}]):
            with self.subTest(bad_side=bad_side):
                with self.assertRaises(ValueError):
                    assert_disjoint(bad_side, val_q)  # type: ignore[arg-type]
                with self.assertRaises(ValueError):
                    assert_disjoint(train_q, bad_side)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
