"""Exercise the teacher protocol with local synthetic commands."""

import fcntl
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from labdojo.train.teacher import _reap, command_teacher


PROMPT = [{"role": "user", "content": "请选择路线。\nInspect first."}]
INSPECT = {"action": {"type": "inspect"}}
SUBMIT = {"submit": {"route": "A"}}
CHILD = """
    import fcntl, sys, time
    from pathlib import Path

    held = Path(sys.argv[1])
    release = held.with_suffix(".release")
    with held.open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        held.with_suffix(".ready").touch()
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline and not release.exists():
            time.sleep(0.01)
"""
WRAPPER = """
    import subprocess, sys, time
    from pathlib import Path

    sys.stdin.buffer.read()
    held, mode, child = sys.argv[1:]
    subprocess.Popen([sys.executable, "-c", child, held])
    deadline = time.monotonic() + 4
    while not Path(held).with_suffix(".ready").exists():
        if time.monotonic() >= deadline:
            sys.exit(9)
        time.sleep(0.01)

    if mode == "timeout":
        time.sleep(12)
    elif mode == "error":
        sys.exit(23)
    else:
        print('{"submit":{"route":"A"}}')
"""


def _command(script, *args):
    return shlex.join([sys.executable, "-B", "-c", dedent(script), *args])


def _reply(raw, *, timeout_s=3):
    return command_teacher(_command("""
        import sys
        sys.stdin.buffer.read()
        sys.stdout.buffer.write(bytes.fromhex(sys.argv[1]))
    """, raw.hex()), timeout_s=timeout_s)


class CommandTeacherTests(unittest.TestCase):
    def test_public_multiturn_roundtrip(self):
        teacher = command_teacher(_command(r"""
            import json, os, sys

            line = sys.stdin.buffer.readline()
            assert line.endswith(b"\n")
            assert sys.stdin.buffer.read() == b""
            assert "LABDOJO_TEACHER_FAKE_SECRET" not in os.environ
            request = json.loads(line)
            assert set(request) == {"messages"}
            messages = request["messages"]
            assert messages[0] == {"role": "user", "content": "请选择路线。\nInspect first."}
            assert sys.argv[1] == "literal ; $HOME $(false)"
            if len(messages) == 1:
                print('{"action":{"type":"inspect"}}')
            else:
                assert messages[1] == {"role": "assistant", "content": '{"action":{"type":"inspect"}}'}
                assert messages[2] == {"role": "user", "content": "public observation"}
                assert len(messages) == 3
                print('{"submit":{"route":"A"}}')
        """, "literal ; $HOME $(false)"))
        with patch.dict(os.environ, {"LABDOJO_TEACHER_FAKE_SECRET": "local test sentinel"}):
            self.assertEqual(teacher(PROMPT), INSPECT)
            self.assertEqual(teacher((*PROMPT, {
                "role": "assistant", "content": json.dumps(INSPECT, separators=(",", ":")),
            }, {"role": "user", "content": "public observation"})), SUBMIT)

    def test_invalid_messages_are_rejected_before_start(self):
        teacher = command_teacher("unused-command")
        for messages in (
            {"messages": PROMPT, "seed": 1}, [], ["public text"],
            [{"role": "system", "content": "synthetic sentinel"}],
            [{"role": "user", "content": ("metadata",)}],
            [{"role": "user", "content": "public", "metadata": "synthetic sentinel"}],
            [{"role": "user", "content": "\ud800"}],
        ):
            with self.subTest(messages=messages), patch("labdojo.train.teacher.subprocess.Popen") as start:
                with self.assertRaisesRegex(ValueError, "teacher messages") as error:
                    teacher(messages)
                self.assertNotIn("synthetic sentinel", str(error.exception))
                start.assert_not_called()

    def test_invalid_reply_is_sanitized(self):
        for raw in (
            b"", b"[]", b"null", b'{"action":{} } {}', b'{"action":{"x":0,"x":1}}',
            b'{"x":NaN}', b'{"x":1e1000}', b'{"x":"\\ud800"}', b'{"x":"\xff"}',
            bytes.fromhex("efbbbf7b7d"), b"private stdout sentinel",
        ):
            with self.subTest(raw=raw[:40]):
                with self.assertRaisesRegex(ValueError, "^teacher reply must be one valid UTF-8 JSON object$"):
                    _reply(raw)(PROMPT)

    def test_invalid_command_timeout_and_launch_errors_are_sanitized(self):
        for command in ("", "''", "'private command sentinel", "x\x00y"):
            with self.subTest(command=command):
                with self.assertRaisesRegex(ValueError, "^invalid teacher command$"):
                    command_teacher(command)
        for timeout in (False, 0, -1, float("inf"), float("nan"), 10**1000):
            with self.subTest(timeout=timeout):
                with self.assertRaisesRegex(ValueError, "^teacher timeout must be finite and positive$"):
                    command_teacher("unused-command", timeout_s=timeout)
        with self.assertRaisesRegex(RuntimeError, "^could not start teacher process$"):
            command_teacher("/definitely-missing-local-teacher private-command-sentinel")(PROMPT)
        command = _command("""
            import sys
            sys.stdin.buffer.read()
            sys.stderr.write("private stderr sentinel")
            print('{"action":{}}')
            sys.exit(7)
        """)
        with self.assertRaisesRegex(RuntimeError, "^teacher process exited unsuccessfully$"):
            command_teacher(command)(PROMPT)

    def test_output_limit_includes_whitespace(self):
        for excess in (0, 1):
            with self.subTest(excess=excess):
                teacher = command_teacher(_command("""
                    import sys
                    sys.stdin.buffer.read()
                    sys.stdout.buffer.write(b"{}" + b" " * ((1 << 20) - 2 + int(sys.argv[1])))
                    sys.stdout.buffer.flush()
                    if int(sys.argv[1]):
                        import time
                        time.sleep(10)
                """, str(excess)), timeout_s=3)
                if excess:
                    with self.assertRaisesRegex(ValueError, "^teacher reply exceeds the 1 MiB limit$"):
                        teacher(PROMPT)
                else:
                    self.assertEqual(teacher(PROMPT), {})

    def test_large_request_and_reply_make_progress_together(self):
        teacher = command_teacher(_command("""
            import json, sys
            sys.stdout.buffer.write(b" " * 300_000)
            sys.stdout.buffer.flush()
            request = json.load(sys.stdin)
            print(json.dumps({"received": len(request["messages"][0]["content"])}))
        """), timeout_s=3)
        self.assertEqual(teacher([{"role": "user", "content": "x" * 300_000}]), {"received": 300_000})

    def assert_lock_released(self, lock):
        deadline = monotonic() + 1
        with lock.open() as handle:
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return
                except BlockingIOError:
                    if monotonic() >= deadline:
                        self.fail("teacher descendant still holds its lock")
                    sleep(0.01)

    def test_descendants_are_stopped_after_success_failure_and_timeout(self):
        for mode in ("success", "error", "timeout"):
            with self.subTest(mode=mode), TemporaryDirectory() as path:
                held = Path(path) / "teacher.lock"
                teacher = command_teacher(_command(WRAPPER, str(held), mode, dedent(CHILD)), timeout_s=2)
                try:
                    if mode == "timeout":
                        with self.assertRaisesRegex(TimeoutError, "^teacher process timed out$"):
                            teacher(PROMPT)
                    elif mode == "error":
                        with self.assertRaisesRegex(RuntimeError, "^teacher process exited unsuccessfully$"):
                            teacher(PROMPT)
                    else:
                        self.assertEqual(teacher(PROMPT), SUBMIT)
                    self.assertTrue(held.with_suffix(".ready").exists())
                    self.assert_lock_released(held)
                finally:
                    held.with_suffix(".release").touch()

    def test_timeout_also_applies_to_blocked_input(self):
        teacher = command_teacher(_command("""
            import time
            time.sleep(10)
        """), timeout_s=0.4)
        with self.assertRaisesRegex(TimeoutError, "^teacher process timed out$"):
            teacher([{"role": "user", "content": "x" * 500_000}])

    def test_previously_reaped_pid_is_not_signaled(self):
        process = subprocess.Popen([sys.executable, "-B", "-c", "pass"], start_new_session=True)
        self.assertEqual(process.wait(timeout=3), 0)
        with patch.object(process, "returncode", None):
            with patch("labdojo.train.teacher.os.killpg") as group, patch("labdojo.train.teacher.os.kill") as direct:
                _reap(process)
                group.assert_not_called()
                direct.assert_not_called()


if __name__ == "__main__":
    unittest.main()
