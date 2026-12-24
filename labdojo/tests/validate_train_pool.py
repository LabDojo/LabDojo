"""用惰性任务验证 Train 中每次尝试的进程、结果和回收边界。"""

from __future__ import annotations

import fcntl
from multiprocessing import active_children, get_start_method
from multiprocessing.process import BaseProcess
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, monotonic_ns, sleep
import unittest
from unittest.mock import patch

from labdojo.train.pool import _PoolProcess, _reap, run_isolated


def _square(item):
    return (item * item, get_start_method())


def _behavior(item):
    if item == "exception":
        raise RuntimeError("TRAIN_POOL_PRIVATE_FAILURE")
    if item == "exit":
        os._exit(23)
    if item == "silent_exit":
        os._exit(0)
    if item == "large":
        return b"abc01234" * (1024 * 1024)
    if item == "unpickleable":
        return lambda: None
    return item


def _record_overlap(item):
    index, directory = item
    root = Path(directory)
    start = monotonic_ns()
    (root / str(index)).touch()
    # 前两次必须重叠，否则测试不能证明真的并行运行。
    deadline = monotonic() + 5
    while not (root / "0").exists() or not (root / "1").exists():
        if monotonic() > deadline:
            raise RuntimeError("overlap handshake timed out")
        sleep(0.01)
    sleep(0.15)
    return index, start, monotonic_ns()


def _retry_once(item):
    path, failure = item
    previous = path.read_text().splitlines() if path.exists() else []
    with path.open("a") as handle:
        handle.write(f"{os.getpid()}\n")
    if not previous:
        if failure == "timeout":
            sleep(10)
        raise RuntimeError("TRAIN_POOL_PRIVATE_RETRY_FAILURE")
    return int(previous[0]), os.getpid()


def _with_child(item):
    path, failure = item
    if failure == "short":
        while not path.with_suffix(".ready").exists():
            sleep(0.01)
        return "short"
    if failure == "refill":
        return "refill"
    code = (
        "import fcntl, pathlib, sys, time\n"
        "path = pathlib.Path(sys.argv[1])\n"
        "with path.open('w') as handle:\n"
        "    fcntl.flock(handle, fcntl.LOCK_EX)\n"
        "    path.with_suffix('.ready').touch()\n"
        "    deadline = time.monotonic() + 15\n"
        "    while time.monotonic() < deadline and not path.with_suffix('.stop').exists():\n"
        "        time.sleep(0.02)\n"
    )
    child = subprocess.Popen([sys.executable, "-B", "-c", code, str(path)])
    if failure in ("return_on_refill", "exit_on_refill"):
        while not path.with_suffix(".release").exists():
            sleep(0.01)
        if failure == "exit_on_refill":
            os._exit(23)
        return "finished"
    if failure == "exit":
        while not path.with_suffix(".ready").exists():
            sleep(0.01)
        os._exit(23)
    child.wait()


class TrainPoolTests(unittest.TestCase):
    def assert_reaped(self, *results):
        for result in results:
            self.assertIsNotNone(result.pid)
            with self.assertRaises(ChildProcessError):
                os.waitpid(result.pid, os.WNOHANG)

    def test_order_spawn_and_serial_parallel_agreement(self):
        items = [9, 0, 3, 7]
        serial = run_isolated(_square, iter(items))
        parallel = run_isolated(_square, items, workers=3)
        expected = [(index * index, "spawn") for index in items]
        for results in (serial, parallel):
            self.assertEqual([result.value for result in results], expected)
            self.assertTrue(all(result.ok and result.error is None for result in results))
            self.assertTrue(all(result.attempts == 1 and result.elapsed_s > 0 for result in results))
            self.assertNotIn(os.getpid(), {result.pid for result in results})
            self.assertEqual(len({result.pid for result in results}), len(items))
            self.assert_reaped(*results)

    def test_concurrency_bound(self):
        with TemporaryDirectory() as directory:
            results = run_isolated(_record_overlap, [(index, directory) for index in range(6)],
                                   workers=2, timeout_s=10)
        self.assertTrue(all(result.ok for result in results), results)
        intervals = [result.value for result in results]
        self.assertEqual([index for index, _, _ in intervals], list(range(6)))
        events = [(moment, delta) for _, start, end in intervals for moment, delta in ((start, 1), (end, -1))]
        current, peak = 0, 0
        for _, delta in sorted(events):
            current += delta
            peak = max(peak, current)
        self.assertEqual((peak, current), (2, 0))
        self.assert_reaped(*results)

    def test_crash_exception_and_large_value(self):
        items = ["exit", "exception", "ok", "silent_exit", "large", "unpickleable", None]
        results = run_isolated(_behavior, items, workers=3)
        self.assertEqual(
            [result.error for result in results],
            ["process_exit", "worker_error", None, "process_exit", None, "serialization_error", None],
        )
        self.assertEqual(results[2].value, "ok")
        self.assertEqual(results[4].value, b"abc01234" * (1024 * 1024))
        self.assertTrue(results[6].ok)
        self.assertIsNone(results[6].value)
        for result in (results[0], results[1], results[3], results[5]):
            self.assertFalse(result.ok)
            self.assertIsNone(result.value)
            self.assertEqual(result.attempts, 1)
        self.assert_reaped(*results)

    def assert_lock_released(self, path):
        deadline = monotonic() + 1.0
        with path.open("r") as handle:
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return
                except BlockingIOError:
                    if monotonic() >= deadline:
                        self.fail("作业结束后孙进程仍持有文件锁")
                    sleep(0.01)

    def assert_group_reaped(self, failure):
        before = {process.pid for process in active_children()}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "held.lock"
            results = run_isolated(_with_child, [(path, failure)], timeout_s=2.0)
            self.assertTrue(path.with_suffix(".ready").exists(), "孙进程未进入等待")
            self.assert_lock_released(path)
        self.assertEqual((results[0].ok, results[0].attempts), (False, 1))
        self.assert_reaped(*results)
        self.assertEqual({process.pid for process in active_children()}, before)
        return results[0]

    def test_timeout_reaps_active_process_group(self):
        result = self.assert_group_reaped("timeout")
        self.assertEqual(result.error, "timeout")
        self.assertGreaterEqual(result.elapsed_s, 2.0)

    def test_abrupt_exit_reaps_process_group(self):
        result = self.assert_group_reaped("exit")
        self.assertEqual(result.error, "process_exit")

    def test_refill_cannot_reap_another_group_leader(self):
        for mode, status in (("return_on_refill", 0), ("exit_on_refill", 23)):
            with self.subTest(mode=mode), TemporaryDirectory() as directory:
                path = Path(directory) / "held.lock"
                starts, observed = [], []
                original_start = BaseProcess.start

                def controlled_start(process):
                    if len(starts) == 2:
                        # 第二个任务已腾出位置。在第三次真实 start() 扫描全局子进程
                        # 前让第一个任务退出，用 WNOWAIT 确认它仍待回收。
                        path.with_suffix(".release").touch()
                        deadline = monotonic() + 3
                        while monotonic() < deadline:
                            state = os.waitid(os.P_PID, starts[0],
                                              os.WEXITED | os.WNOWAIT | os.WNOHANG)
                            if state is not None and state.si_pid == starts[0]:
                                observed.append(state.si_status)
                                break
                            sleep(0.005)
                    original_start(process)
                    starts.append(process.pid)

                tasks = [(path, role) for role in (mode, "short", "refill")]
                try:
                    with patch.object(BaseProcess, "start", controlled_start):
                        results = run_isolated(_with_child, tasks, workers=2, timeout_s=8)
                    self.assertEqual(observed, [status])
                    self.assertEqual([r.pid for r in results], starts)
                    self.assertEqual([r.error for r in results],
                                     ["process_exit" if status else None, None, None])
                    self.assertEqual([r.value for r in results],
                                     [None if status else "finished", "short", "refill"])
                    self.assert_reaped(*results)
                    self.assert_lock_released(path)
                finally:
                    # 负例失败时也让真实的孙进程退出，避免留下持锁进程。
                    path.with_suffix(".stop").touch()
                    if path.exists():
                        self.assert_lock_released(path)

    def test_reaped_pid_is_never_signaled(self):
        process = _PoolProcess(target=_square, args=(1,))
        process.start()
        process.join()
        try:
            self.assertEqual(process.exitcode, 0)
            with self.assertRaises(ChildProcessError):
                os.waitpid(process.pid, os.WNOHANG)
            with patch("os.killpg") as group_signal, patch("os.kill") as direct_signal:
                for stop in (False, True):
                    _reap(process, stop=stop)
                group_signal.assert_not_called()
                direct_signal.assert_not_called()
        finally:
            process.close()

    def test_interrupted_parent_reaps_all_workers(self):
        before = {process.pid for process in active_children()}
        pids = set()

        def interrupt(*args, **kwargs):
            pids.update({process.pid for process in active_children()} - before)
            raise KeyboardInterrupt

        with patch("labdojo.train.pool.wait", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                run_isolated(sleep, [5, 5, 5], workers=2)
        self.assertEqual(len(pids), 2)
        for pid in pids:
            with self.assertRaises(ChildProcessError):
                os.waitpid(pid, os.WNOHANG)
        self.assertEqual({process.pid for process in active_children()}, before)

    def test_retries_have_one_final_result_per_input(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            tasks = [(root / failure, failure) for failure in ("exception", "timeout")]
            results = run_isolated(_retry_once, tasks, workers=2, timeout_s=1.5, retries=1)
            self.assertEqual(len(results), len(tasks))
            for result, (path, _) in zip(results, tasks):
                self.assertTrue(result.ok, result)
                self.assertEqual(result.attempts, 2)
                first_pid, second_pid = result.value
                self.assertNotEqual(first_pid, second_pid)
                self.assertEqual(second_pid, result.pid)
                self.assertEqual(path.read_text().splitlines(), [str(first_pid), str(second_pid)])
                with self.assertRaises(ChildProcessError):
                    os.waitpid(first_pid, os.WNOHANG)
        exhausted, neighbor = run_isolated(_behavior, ["exception", 7], workers=2, retries=2)
        self.assertEqual((exhausted.error, exhausted.attempts), ("worker_error", 3))
        self.assertEqual((neighbor.value, neighbor.attempts), (7, 1))
        self.assert_reaped(*results, exhausted, neighbor)

    def test_empty_validation_and_start_failure(self):
        self.assertEqual(run_isolated(_square, iter(()), workers=2, retries=0), [])
        for option, values in (
            ("workers", (0, -1, 1.5, True)),
            ("retries", (-1, 1.5, True)),
            ("timeout_s", (0, -1, float("nan"), float("inf"), True, "1", 10**1000)),
        ):
            for value in values:
                with self.subTest(option=option, value=type(value).__name__):
                    with self.assertRaisesRegex(ValueError, option):
                        run_isolated(_square, [], **{option: value})
        with self.assertRaisesRegex(TypeError, "worker"):
            run_isolated(None, [])
        failed, valid = run_isolated(_behavior, [lambda: None, 5], workers=2, retries=1)
        self.assertEqual((failed.ok, failed.value, failed.error, failed.attempts, failed.pid),
                         (False, None, "start_error", 2, None))
        self.assertEqual((valid.ok, valid.value, valid.attempts), (True, 5, 1))
        self.assert_reaped(valid)


if __name__ == "__main__":
    unittest.main()
