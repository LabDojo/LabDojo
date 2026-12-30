"""Exercise private local sessions from outside the source tree without touching an existing lab."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from http.client import HTTPConnection
from io import StringIO
import json
import os
from pathlib import Path
import shlex
import socket
import stat
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from labdojo import local_session
from labdojo.labworld.layout import full_scenario_path
from labdojo.paths import REPO


class LocalSessions(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="ldj-", dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "sessions"
        self.root.mkdir(mode=0o700)
        self.second = self.base / "other"
        self.second.mkdir()
        self.env = dict(os.environ, PYTHONPATH=str(REPO), LABDOJO_SESSION_DIR=str(self.root))
        for key in ("LAB_SOCKET", "LAB_TOKEN_FILE"):
            self.env.pop(key, None)
        self.addCleanup(self.close_sessions)

    def close_sessions(self):
        if any(self.root.iterdir()):
            for name in ("default", "control"):
                self.lab("stop", "--session", name)
        self.assertFalse(list(self.root.iterdir()))

    def lab(self, *args, cwd=None, env=None, error=None, module="labdojo", text=False):
        flags = [] if text else ["--json"]
        proc = subprocess.run([sys.executable, "-PB", "-m", module, *flags, *args],
                              cwd=cwd or self.base, env=self.env | (env or {}), text=True,
                              capture_output=True, timeout=90)
        self.assertEqual(proc.returncode, error[0] if error else 0, args[:1])
        self.assertFalse(proc.stderr)
        for token in self.root.glob("*/token"):
            if token.is_file() and not token.is_symlink():
                self.assertFalse(token.read_text().strip() in proc.stdout)
        if text:
            return proc.stdout
        frame = json.loads(proc.stdout)
        self.assertEqual(frame["ok"], error is None)
        if error:
            self.assertEqual(frame["error"]["error_id"], error[1])
            self.assertFalse(str(self.base) in proc.stdout)
        else:
            return frame["result"]

    def simultaneous(self, action):
        with ThreadPoolExecutor(2) as pool:
            return sorted(pool.map(lambda _: self.lab(action)["status"], range(2)))

    def test_opt_in_live_panel_belongs_to_one_local_session(self):
        self.lab("start", "--panel-port", "0", error=(2, "InvalidSessionOptions"))
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            reserved.listen()
            port = reserved.getsockname()[1]
            options = ("--panel-port", str(port))
            self.lab("start", *options, error=(2, "PanelUnavailable"))
            self.assertFalse(list(self.root.iterdir()))
        started = self.lab("start", *options)
        self.assertEqual(started["panel_url"], f"http://127.0.0.1:{port}/?view=pipetting")
        self.assertEqual(self.lab("start", *options)["status"], "already_running")
        self.lab("start", *options, env={"LAB_SOCKET": "assigned"}, error=(2, "AssignedConnection"))
        self.lab("start", "--session", "control")
        self.lab("start", "--session", "control", *options, error=(2, "SessionConflict"))
        self.lab("--session", "control", "list")
        self.lab("read", "opentrons_flex", "deck")
        conn = HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            conn.request("GET", "/api/pipetting/state", headers={"X-LabDojo-Observer": "1"})
            state = json.loads(conn.getresponse().read())
        finally:
            conn.close()
        self.assertEqual((state["session"], state["revision"]), ("default", 1))
        self.assertEqual(state["events"][0]["operations"][0]["action"], "read deck")
        self.assertEqual(self.lab("stop")["status"], "stopped")
        with self.assertRaises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", port), timeout=2)

    def test_copied_command_targets_observed_session(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self.lab("start")
        other = ("--session", "control")
        self.lab("start", *other, "--panel-port", str(port))
        action = ("call", "opentrons_flex", "configure_deck")
        self.lab(*other, *action, "--placements", '{"source":"C2"}')
        conn = HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            conn.request("GET", "/api/pipetting/state", headers={"X-LabDojo-Observer": "1"})
            state = json.loads(conn.getresponse().read())
        finally:
            conn.close()
        command = state["events"][0]["operations"][0]["exchange"]
        self.assertFalse(command["partial"])
        args = shlex.split(command["cli"])
        self.assertEqual(args[:3], ["labdojo", *other])
        self.lab(*other, *action, "--preset", "default")
        self.lab(*args[1:], env={"LAB_SOCKET": "assigned"}, error=(2, "AssignedConnection"))
        self.lab(*args[1:])
        for prefix, site in ((other, "C2"), ((), "D2")):
            deck = self.lab(*prefix, "read", "opentrons_flex", "deck")["deck"]
            self.assertEqual(deck["slots"]["source"]["site"], site)

    def test_cross_process_experiment_and_host_protection(self):
        self.assertEqual(self.simultaneous("start"), ["already_running", "started"])
        default, = self.root.iterdir()
        self.assertEqual(stat.S_IMODE(default.stat().st_mode), 0o700)
        for path in default.iterdir():
            self.assertEqual(stat.S_IMODE(path.lstat().st_mode), 0o600)
        self.assertTrue((default / "lab.sock").is_socket())
        self.assertEqual(self.lab("task", cwd=self.second)["transport_mode"], "auto")
        self.lab("task", module="labdojo.cli", error=(5, "MissingServiceConfiguration"))
        self.lab("start", "--transport-mode", "direct", error=(2, "SessionConflict"))
        other = ("--session", "control")
        self.assertEqual(self.lab("start", *other, "--transport-mode", "direct"),
                         {"session": "control", "status": "started"})
        self.assertEqual(self.lab(*other, "task")["transport_mode"], "direct")
        named, = set(self.root.iterdir()) - {default}
        explicit = {"LAB_SOCKET": str(named / "lab.sock"), "LAB_TOKEN_FILE": str(named / "token")}
        self.assertEqual(self.lab("task", env=explicit)["transport_mode"], "direct")
        # Even a foreground server must not reuse an active socket or overwrite
        # a host credential via a different socket. Keep both labs live.
        for sock, token in ((named / "lab.sock", self.base / "unused"),
                            (self.base / "unused", named / "token")):
            proc = subprocess.run(
                [sys.executable, "-PB", "-m", "labdojo", "serve", "--socket", str(sock), "--token-file", str(token)],
                cwd=self.second, env=self.env | explicit, text=True, capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("AssignedConnection", proc.stderr)
            self.assertNotIn(str(self.base), proc.stderr + proc.stdout)
            self.assertFalse((self.base / "unused").exists())
            self.assertEqual(self.lab("task", env=explicit)["transport_mode"], "direct")
        for env in (explicit, {"LAB_SOCKET": ""}, {"LAB_TOKEN_FILE": explicit["LAB_TOKEN_FILE"]}):
            for args in [("start",), ("stop",), (*other, "stop"), (*other, "list")]:
                self.lab(*args, env=env, error=(2, "AssignedConnection"))
            if env != explicit:
                self.lab("task", env=env, error=(5, "MissingServiceConfiguration"))

        self.assertTrue(self.lab("list", text=True).strip())
        plates = self.lab("list", "--kind", "plates")["plates"]
        plate = next(p for p in plates if p["available"] and not p["sealed"])
        readers = self.lab("list", "--action", "read_absorbance")["devices"]
        reader = next(name for name, row in readers.items() if row["available"] and row["asset"] == "absorbance_reader")
        trip = self.lab("transfer", plate["id"], "--to", reader, cwd=self.second)
        self.assertGreater(trip["moves"], 0)
        self.assertEqual(self.lab(*other, "list", "--kind", "plates")["plates"], plates)
        self.lab("call", reader, "close_tray")
        job = self.lab("call", reader, "read_absorbance", "--wavelength", "450", "--wells", "A1")["job"]
        self.lab("wait", job, cwd=self.second)
        result = self.lab("result", job)
        self.assertEqual((result["device"], result["plate_id"], result["status"]), (reader, plate["id"], "completed"))
        self.assertIn("absorbance_od", result["measurements"][0])
        self.assertEqual(self.simultaneous("stop"), ["already_stopped", "stopped"])
        self.assertFalse(default.exists())
        self.lab("list", error=(5, "MissingServiceConfiguration"))
        self.assertEqual(self.lab(*other, "task")["transport_mode"], "direct")
        self.assertEqual(self.lab(*other, "stop")["status"], "stopped")
        self.assertFalse(named.exists())

    def test_foreground_protects_offline_assignment_and_existing_files(self):
        sock, token = self.base / "host.sock", self.base / "host.tok"
        token.write_text("reserved-test-file", encoding="utf-8")
        command = [sys.executable, "-PB", "-m", "labdojo", "serve",
                   "--socket", str(sock), "--token-file", str(token)]
        for extra, error in (
            ({"LAB_SOCKET": str(sock), "LAB_TOKEN_FILE": str(token)}, "AssignedConnection"),
            ({"LAB_TOKEN_FILE": str(token)}, "AssignedConnection"),
            ({"LAB_SOCKET": ""}, "AssignedConnection"),
            ({}, "EndpointInUse"),
        ):
            proc = subprocess.run(command, cwd=self.second, env=self.env | extra, text=True,
                                  capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 2)
            self.assertIn(error, proc.stderr)
            self.assertNotIn(str(self.base), proc.stderr + proc.stdout)
            self.assertEqual(token.read_text(encoding="utf-8"), "reserved-test-file")
            self.assertFalse(sock.exists())

    def test_only_one_foreground_owner(self):
        # Two genuinely independent launchers compete for each resource in turn.
        for shared in ("socket", "credential"):
            addresses = [
                (self.base / ("s.sock" if shared == "socket" else f"s{i}.sock"),
                 self.base / ("s.tok" if shared == "credential" else f"s{i}.tok"))
                for i in range(2)
            ]
            children = []
            try:
                for sock, token in addresses:
                    children.append(subprocess.Popen(
                        [sys.executable, "-PB", "-m", "labdojo", "serve",
                         "--socket", str(sock), "--token-file", str(token)],
                        cwd=self.second, env=self.env, stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True))
                deadline = time.monotonic() + 60
                while all(proc.poll() is None for proc in children) and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertCountEqual([proc.poll() for proc in children], [None, 2])
                owner = next(i for i, proc in enumerate(children) if proc.poll() is None)
                self.assertIn("EndpointInUse", children[1 - owner].communicate(timeout=5)[1])
                sock, token = addresses[owner]
                while not sock.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                env = {"LAB_SOCKET": str(sock), "LAB_TOKEN_FILE": str(token)}
                self.assertEqual(self.lab("task", env=env)["transport_mode"], "auto")
                self.assertEqual(set(p for pair in addresses for p in pair if p.exists()), {sock, token})
            finally:
                for proc in children:
                    if proc.poll() is None:
                        proc.terminate()
                    try:
                        proc.communicate(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.communicate()
            self.assertFalse(any(p.exists() for pair in addresses for p in pair))

    def test_retiring_foreground_server_preserves_replacement(self):
        from labdojo.cli.server import Service

        sock = self.base / "turnover.sock"
        token = self.base / "turnover.tok"
        env = {"LAB_SOCKET": str(sock), "LAB_TOKEN_FILE": str(token)}
        with Service(sock, token) as retiring:
            self.assertEqual(self.lab("task", env=env)["transport_mode"], "auto")
            sock.rename(self.base / "retired.sock")
            token.rename(self.base / "retired.tok")
            with Service(sock, token, transport_mode="direct"):
                retiring.shutdown()
                self.assertTrue(sock.is_socket())
                self.assertTrue(token.is_file())
                self.assertEqual(self.lab("task", env=env)["transport_mode"], "direct")
        self.assertFalse(sock.exists())
        self.assertFalse(token.exists())

    def test_scenario_and_path_checks(self):
        self.lab("start", "--session", "../escape", error=(2, "InvalidSessionName"))
        self.lab("start", env={"LABDOJO_SESSION_DIR": str(self.base / ("x" * 108))},
                 error=(5, "SessionPathTooLong"))
        self.lab("start", "--scenario", "x", "--transport-mode", "auto", error=(2, "InvalidSessionOptions"))
        self.lab("start", "--scenario", str(self.base / "missing"), error=(2, "InvalidScenario"))
        self.assertFalse(list(self.root.iterdir()))
        scenario = self.base / "custom scenario.toml"
        scenario.write_bytes(full_scenario_path().read_bytes())
        self.assertEqual(self.lab("start", "--scenario", scenario.name)["status"], "started")
        self.assertNotIn("transport_mode", self.lab("task", cwd=self.second))
        directory, = self.root.iterdir()
        alias = self.base / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        self.lab("stop", env={"LABDOJO_SESSION_DIR": str(alias)}, error=(5, "SessionUnavailable"))
        directory.chmod(0o755)
        try:
            self.lab("task", error=(5, "SessionUnavailable"))
        finally:
            directory.chmod(0o700)
        ready = directory / "ready"
        saved = ready.read_bytes()
        ready.unlink()
        ready.symlink_to(scenario)
        try:
            self.lab("stop", error=(5, "SessionUnavailable"))
            self.assertEqual(scenario.read_bytes(), full_scenario_path().read_bytes())
        finally:
            ready.unlink()
            ready.write_bytes(saved)
            ready.chmod(0o600)
        self.assertTrue(self.lab("task"))
        self.assertEqual(self.lab("stop")["status"], "stopped")

    def test_crash_leaves_no_authority_to_stop_a_reused_pid(self):
        # Retain our actual unreaped child handle. Production stores no PID.
        children = []
        spawn = subprocess.Popen

        def observe(*args, **kwargs):
            child = spawn(*args, **kwargs)
            children.append(child)
            return child

        with (patch.dict(os.environ, self.env, clear=True), patch.object(subprocess, "Popen", observe),
              redirect_stdout(StringIO())):
            self.assertEqual(local_session.main(["start"]), 0)
        worker, = children
        self.assertIsNone(worker.poll())
        worker.kill()
        worker.wait(timeout=10)
        directory, = self.root.iterdir()
        self.assertTrue((directory / "lab.sock").is_socket())
        with patch.dict(os.environ, self.env, clear=True), patch("os.kill") as send, redirect_stdout(StringIO()):
            self.assertEqual(local_session.main(["stop"]), 0)
            send.assert_not_called()
        self.assertFalse(directory.exists())
        self.assertEqual(self.lab("start")["status"], "started")
        self.assertTrue(self.lab("task"))
        self.assertEqual(self.lab("stop")["status"], "stopped")


if __name__ == "__main__":
    unittest.main()
