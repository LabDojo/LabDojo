"""Run a trusted local teacher on the public dispatch dialogue."""

from collections.abc import Callable, Sequence
from contextlib import suppress
import math
import os
import selectors
import shlex
import signal
import subprocess
from time import monotonic

from labdojo.evalkit.task import canonical, parse


_MAX_REPLY_BYTES = 1 << 20
_IO_CHUNK = 64 * 1024
_EXIT_CHECK_S = 0.02


def _request(messages: Sequence[dict[str, str]]) -> bytes:
    if type(messages) not in (list, tuple) or not messages:
        raise ValueError("teacher messages must be a nonempty list or tuple")
    public = []
    for message in messages:
        if (type(message) is not dict or message.keys() != {"role", "content"}
                or type(message["role"]) is not str or message["role"] not in ("user", "assistant")
                or type(message["content"]) is not str):
            raise ValueError("teacher messages require a user or assistant role and text content")
        public.append({"role": message["role"], "content": message["content"]})
    try:
        return (canonical({"messages": public}) + "\n").encode("utf-8")
    except UnicodeError:
        raise ValueError("teacher messages must be valid UTF-8") from None


def _exited(process: subprocess.Popen) -> bool:
    status = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    return status is not None and status.si_pid == process.pid


def _reap(process: subprocess.Popen) -> None:
    if process.returncode is not None:
        return
    # Keep the leader's PID reserved until the group signal has been sent.
    try:
        exited = _exited(process)
    except ChildProcessError:
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        # macOS can report EPERM for a group containing only exited processes.
        if not exited:
            with suppress(ProcessLookupError):
                os.kill(process.pid, signal.SIGKILL)
    process.wait()


def _exchange(process: subprocess.Popen, request: bytes, deadline: float) -> bytes:
    pending = memoryview(request)
    output = bytearray()
    with selectors.DefaultSelector() as selector:
        os.set_blocking(process.stdin.fileno(), False)
        os.set_blocking(process.stdout.fileno(), False)
        selector.register(process.stdin, selectors.EVENT_WRITE)
        selector.register(process.stdout, selectors.EVENT_READ)
        while selector.get_map() or process.returncode is None:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("teacher process timed out")
            if process.returncode is None and _exited(process):
                # Reap even if a descendant inherited stdout and has yet to close it.
                _reap(process)
            for key, event in selector.select(min(remaining, _EXIT_CHECK_S)):
                if event == selectors.EVENT_WRITE:
                    try:
                        sent = os.write(key.fd, pending[:_IO_CHUNK])
                    except BrokenPipeError:
                        raise RuntimeError("teacher process closed stdin before receiving the request") from None
                    pending = pending[sent:]
                    if not pending:
                        selector.unregister(process.stdin)
                        process.stdin.close()
                else:
                    room = _MAX_REPLY_BYTES - len(output)
                    chunk = os.read(key.fd, min(_IO_CHUNK, room + 1))
                    if not chunk:
                        selector.unregister(process.stdout)
                    elif len(chunk) > room:
                        raise ValueError("teacher reply exceeds the 1 MiB limit")
                    else:
                        output.extend(chunk)
    return bytes(output)


def command_teacher(
    command: str, *, timeout_s: float = 30.0,
) -> Callable[[Sequence[dict[str, str]]], dict]:
    """Return a fresh-process teacher for each call on a POSIX system.

    The command receives one UTF-8 JSON line and returns one JSON object.
    The trusted command and its children must stay in the process group.
    """
    if type(command) is not str:
        raise ValueError("teacher command must be a command string")
    try:
        argv = shlex.split(command)
    except ValueError:
        raise ValueError("invalid teacher command") from None
    if not argv or not argv[0] or any("\x00" in arg for arg in argv):
        raise ValueError("invalid teacher command")
    try:
        valid_timeout = type(timeout_s) in (int, float) and math.isfinite(timeout_s) and timeout_s > 0
    except OverflowError:
        valid_timeout = False
    if not valid_timeout:
        raise ValueError("teacher timeout must be finite and positive")
    if os.name != "posix" or not hasattr(os, "waitid") or not hasattr(os, "WNOWAIT"):
        raise RuntimeError("teacher process groups require POSIX waitid support")

    def decide(messages: Sequence[dict[str, str]]) -> dict:
        request = _request(messages)
        deadline = monotonic() + timeout_s
        try:
            process = subprocess.Popen(
                argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                start_new_session=True, env={"PATH": os.environ.get("PATH", os.defpath)},
            )
        except (OSError, ValueError):
            raise RuntimeError("could not start teacher process") from None
        try:
            try:
                output = _exchange(process, request, deadline)
            finally:
                try:
                    _reap(process)
                finally:
                    process.stdin.close()
                    process.stdout.close()
        except TimeoutError:
            raise
        except OSError:
            raise RuntimeError("could not communicate with teacher process") from None
        if process.returncode != 0:
            raise RuntimeError("teacher process exited unsuccessfully")
        try:
            decision = parse(output.decode("utf-8"))
        except (ValueError, RecursionError):
            raise ValueError("teacher reply must be one valid UTF-8 JSON object") from None
        if type(decision) is not dict:
            raise ValueError("teacher reply must be one valid UTF-8 JSON object")
        return decision

    return decide
