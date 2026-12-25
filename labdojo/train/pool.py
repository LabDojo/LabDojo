"""有界 spawn 执行器，供可信的本地 Train 策略使用。"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from math import isfinite
from multiprocessing.connection import wait
from multiprocessing.context import SpawnProcess
from multiprocessing.popen_spawn_posix import Popen as SpawnPopen
from multiprocessing.process import BaseProcess
import os
from pathlib import Path
import pickle
import signal
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Generic, TypeVar, cast


Item = TypeVar("Item")
Value = TypeVar("Value")


class _PoolPopen(SpawnPopen):
    """保留组长的退出状态，直到执行器清理进程组并阻塞 join。"""

    def poll(self, flag=os.WNOHANG):
        # CPython 在任意 Process.start() 或 active_children() 时会对全局子进程
        # 调用 poll()。只让本池的非阻塞查询读缓存，避免它们先 waitpid 回收组长。
        if flag & os.WNOHANG:
            return self.returncode
        return super().poll(flag)


class _PoolProcess(SpawnProcess):
    _Popen = _PoolPopen


@dataclass(frozen=True, slots=True)
class IsolatedResult(Generic[Value]):
    ok: bool
    value: Value | None
    error: str | None
    attempts: int
    elapsed_s: float
    pid: int | None


@dataclass(slots=True)
class _Task(Generic[Item]):
    index: int
    item: Item
    attempts: int = 0
    elapsed_s: float = 0.0


@dataclass(slots=True)
class _Attempt(Generic[Item]):
    task: _Task[Item]
    process: BaseProcess
    request_path: Path
    result_path: Path
    started: float
    deadline: float


def _publish(path: Path, error: str | None, value=None) -> None:
    with path.open("wb") as handle:
        pickle.dump((error, value), handle, protocol=pickle.HIGHEST_PROTOCOL)


def _worker_main(request_path: Path, result_path: Path) -> None:
    error, value = None, None
    try:
        os.setsid()
    except OSError:
        error = "start_error"
    if error is None:
        try:
            with request_path.open("rb") as handle:
                worker, item = pickle.load(handle)
        except BaseException:
            error = "serialization_error"
        else:
            try:
                value = worker(item)
            except BaseException:
                error = "worker_error"
    try:
        _publish(result_path, error, value)
    except BaseException:
        try:
            _publish(result_path, "serialization_error")
        except OSError:
            # 缺失或截断的文件由父进程分类。
            pass


def _reap(process: BaseProcess, *, stop: bool) -> None:
    # WNOWAIT 再次确认 PID 归属。在同组后代清理之前，不能用 join 消费退出状态。
    if hasattr(os, "waitid") and hasattr(os, "WNOWAIT"):
        flags = os.WEXITED | os.WNOWAIT | (os.WNOHANG if stop else 0)
        try:
            os.waitid(os.P_PID, process.pid, flags)
        except ChildProcessError:
            process.join()
            return
    elif not stop or process.exitcode is not None:
        process.join()
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (PermissionError, ProcessLookupError):
        # macOS 在组中只剩已退出的进程时可返回 EPERM。仍在启动时则可能尚未建组。
        if stop and process.exitcode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
    process.join()


def _read_outcome(path: Path) -> tuple[str | None, object]:
    try:
        with path.open("rb") as handle:
            return pickle.load(handle)
    except FileNotFoundError:
        return "process_exit", None
    except Exception:
        return "serialization_error", None


def validate_pool_options(*, workers: int, timeout_s: float, retries: int) -> None:
    """Reject invalid worker configuration before creating any rollout artifacts."""
    if type(workers) is not int or workers < 1:
        raise ValueError("workers must be a positive integer")
    if type(retries) is not int or retries < 0:
        raise ValueError("retries must be a nonnegative integer")
    if type(timeout_s) not in (int, float) or timeout_s <= 0:
        raise ValueError("timeout_s must be finite and positive")
    try:
        finite_timeout = isfinite(timeout_s)
    except OverflowError:
        finite_timeout = False
    if not finite_timeout:
        raise ValueError("timeout_s must be finite and positive")


def run_isolated(
    worker: Callable[[Item], Value],
    items: Iterable[Item],
    *,
    workers: int = 1,
    timeout_s: float = 30.0,
    retries: int = 0,
) -> list[IsolatedResult[Value]]:
    """按输入顺序返回结果。worker 须为可 pickle 的模块顶层函数。

    timeout_s 按每次子进程启动计时。retries 是失败后的最多额外尝试次数。
    elapsed_s 累加每次尝试的耗时，pid 是最后一次尝试的子进程号，
    启动失败时可为空。error 使用固定分类，worker 的异常文本不进入结果。
    """
    if not callable(worker):
        raise TypeError("worker must be callable")
    validate_pool_options(workers=workers, timeout_s=timeout_s, retries=retries)

    pending = deque(_Task(index, item) for index, item in enumerate(items))
    results: list[IsolatedResult[Value] | None] = [None] * len(pending)
    if not pending:
        return []
    active: dict[int, _Attempt[Item]] = {}

    def record(task: _Task[Item], started: float, pid: int | None,
               error: str | None, value: object = None) -> None:
        task.elapsed_s += monotonic() - started
        if error is not None and task.attempts <= retries:
            pending.append(task)
        else:
            results[task.index] = IsolatedResult(
                error is None, cast(Value | None, value), error, task.attempts, task.elapsed_s, pid
            )

    # 文件传输无需让父进程并行读取正在写入的结果管道。
    with TemporaryDirectory(prefix="labdojo-train-") as directory:
        root = Path(directory)
        try:
            while pending or active:
                while pending and len(active) < workers:
                    task = pending.popleft()
                    task.attempts += 1
                    started = monotonic()
                    key_name = f"{task.index}.{task.attempts}"
                    request_path = root / f"{key_name}.request"
                    result_path = root / f"{key_name}.result"
                    process = _PoolProcess(target=_worker_main, args=(request_path, result_path))
                    try:
                        with request_path.open("wb") as handle:
                            pickle.dump((worker, task.item), handle, protocol=pickle.HIGHEST_PROTOCOL)
                        deadline = monotonic() + timeout_s
                        process.start()
                        active[process.sentinel] = _Attempt(
                            task, process, request_path, result_path, started, deadline
                        )
                    except BaseException as exc:
                        pid = process.pid
                        if pid is not None:
                            active.pop(process.sentinel, None)
                            _reap(process, stop=True)
                        process.close()
                        if not isinstance(exc, Exception):
                            raise
                        request_path.unlink(missing_ok=True)
                        record(task, started, pid, "start_error")

                if not active:
                    continue
                nearest = min(attempt.deadline for attempt in active.values())
                ready = set(wait(active, timeout=max(0.0, min(60.0, nearest - monotonic()))))
                now = monotonic()
                expired = [
                    key for key, attempt in active.items()
                    if key not in ready and attempt.deadline <= now
                ]
                for key in (*expired, *ready):
                    attempt = active[key]
                    process = attempt.process
                    pid = process.pid
                    timed_out = key not in ready
                    _reap(process, stop=timed_out)
                    exit_code = process.exitcode
                    del active[key]
                    process.close()
                    if timed_out:
                        error, value = "timeout", None
                    elif exit_code != 0:
                        error, value = "process_exit", None
                    else:
                        error, value = _read_outcome(attempt.result_path)
                    attempt.request_path.unlink(missing_ok=True)
                    attempt.result_path.unlink(missing_ok=True)
                    record(attempt.task, attempt.started, pid, error, value)
        finally:
            for attempt in active.values():
                _reap(attempt.process, stop=True)
                attempt.process.close()

    return cast("list[IsolatedResult[Value]]", results)
