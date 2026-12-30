"""Local-only session selection and lifecycle for the full LabDojo CLI.

The parent directory lock serializes discovery, startup and cleanup. A separate
lock on the session directory lives in the service process until it exits.
No PID or connection path is read from a registry. The thin client and the
public service protocol have no access to these lifecycle operations.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import signal
import socket
import stat
import subprocess
import sys
import time

from labdojo.labworld.transport import DEFAULT_MODE, MODES

from .cli import client
from .cli.receipt import EXIT_COMMUNICATION_ERROR, EXIT_VALIDATION_ERROR, Receipt


class _Error(Exception):
    def __init__(self, error_id, message, code=EXIT_COMMUNICATION_ERROR):
        super().__init__(message)
        self.error_id = error_id
        self.code = code


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse may quote arbitrary argument values, including sensitive paths.
        raise _Error("InvalidSessionOptions", self.format_usage().strip(), EXIT_VALIDATION_ERROR)


def _name(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", value):
        raise _Error("InvalidSessionName", "Use 1 to 64 ASCII letters, digits, dots, underscores or "
                     "hyphens, starting with a letter or digit.", EXIT_VALIDATION_ERROR)
    return value


def _options(command, args, prefix):
    parser = _Parser(prog=f"labdojo {command}", allow_abbrev=False,
                     description=f"{command.capitalize()} a private local simulation. "
                                 "Use a host-assigned connection directly when provided.")
    parser.add_argument("--session", metavar="NAME", action="append", help="Local session name (default: default).")
    parser.add_argument("--json", action="store_true", help="Print a JSON receipt.")
    parser.set_defaults(scenario=None, transport_mode=None, panel_port=None)
    if command == "start":
        parser.add_argument("--panel-port", type=int, metavar="PORT",
                            help="Show live well contents on this computer (interactive LabWorld only, never for blind runs).")
        source = parser.add_mutually_exclusive_group()
        source.add_argument("--scenario", metavar="TOML", help="Scenario file with its own transport policy.")
        source.add_argument("--transport-mode", choices=MODES, help="Transport policy for the full lab (default: auto).")
    options = parser.parse_args(args)
    if options.panel_port is not None and not 1 <= options.panel_port <= 65535:
        parser.error("invalid panel port")
    names = prefix + (options.session or [])
    if len(names) > 1:
        parser.error("duplicate session")
    return _name(names[0] if names else "default"), options


def _digest(value):
    return sha256(json.dumps(value).encode()).hexdigest()


def _location(name):
    # Keep the default socket short, including on macOS. Hash names for
    # case-insensitive filesystems and distinguish checkouts and virtualenvs.
    uid = os.geteuid()
    key = _digest((uid, str(Path.home()), sys.prefix, str(Path(__file__).resolve()), name))
    root = Path(os.environ.get("LABDOJO_SESSION_DIR", f"/tmp/labdojo-{uid}"))
    if not root.is_absolute() or ".." in root.parts:
        raise OSError("invalid session directory")
    root = root.parent.resolve(strict=True) / root.name
    for parent in root.parents:
        info = parent.lstat()
        if info.st_uid not in (0, uid) or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX):
            raise OSError("unsafe parent")
    path = root / key[:24]
    # The worker can bind a relative path even when a different shell cannot
    # connect by absolute path. Reject that setup before starting a service.
    if len(os.fsencode(path / "lab.sock")) > (107 if sys.platform.startswith("linux") else 103):
        raise _Error("SessionPathTooLong", "Choose a shorter absolute LABDOJO_SESSION_DIR.")
    return path


@contextmanager
def _directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise OSError("unsafe session directory")
        yield fd
    finally:
        # Never unlock explicitly. The service inherits the open description.
        os.close(fd)


def _available(fd):
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def _check(path):
    info = path.lstat()
    kind = stat.S_ISSOCK if path.name == "lab.sock" else stat.S_ISREG
    if (path.name not in {"lab.sock", "token", "ready", "stop"} or not kind(info.st_mode)
            or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
        raise OSError("unsafe session entry")
    return info.st_ino, info.st_ctime_ns


def _identity(path, key):
    return _digest((key, path.stat().st_ino, _check(path / "lab.sock"), _check(path / "token")))


def _read(path):
    entry = _check(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (info.st_ino, info.st_ctime_ns) != entry or info.st_size > 256:
            raise OSError("invalid session file")
        return os.read(fd, 256).decode("ascii").strip()
    finally:
        os.close(fd)


def _clean(path):
    entries = list(path.iterdir())
    for entry in entries:
        _check(entry)
    for entry in entries:
        entry.unlink()
    path.rmdir()


def _launch(path, lease, source, mode, config, panel):
    # Pass the scenario privately. The child imports the same installation even
    # when the launcher is a source checkout and cwd is outside the repository.
    local, remote = socket.socketpair()
    with local, remote:
        root = str(Path(__file__).resolve().parents[1])
        process = subprocess.Popen(
            [sys.executable, "-PB", "-m", __name__, str(lease), str(remote.fileno())],
            env=dict(os.environ, PYTHONPATH=root), start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            pass_fds=(lease, remote.fileno()),
        )
        remote.close()
        try:
            local.settimeout(60)
            local.sendall(json.dumps([path.name, source, mode, config, panel]).encode() + b"\n")
            result = local.recv(1)
            if result == b"C":
                raise _Error("InvalidScenario", "Check the scenario and its layout.", EXIT_VALIDATION_ERROR)
            if result == b"P":
                raise _Error("PanelUnavailable", "Choose an unused port and a full-v2 LabWorld with pipetting decks (v7 or newer).",
                             EXIT_VALIDATION_ERROR)
            if result != b"R":
                raise _Error("SessionStartupFailed", "The local simulation could not start.")
            local.sendall(b"K")
        except BaseException:
            local.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                # Only this still-unreaped direct child can be signalled.
                process.kill()
                process.wait()
            raise


def _worker(lease, channel):
    from .cli.server import Service
    from .cli.unified_world import UnifiedWorldConfigError

    os.fchdir(lease)
    os.umask(0o077)
    with socket.socket(fileno=channel) as control:
        with control.makefile("rb") as stream:
            key, source, mode, config, panel = json.loads(stream.readline())
        if panel:
            from .interfaces.pipetting_panel import ObservedService as Service
        try:
            service = Service("lab.sock", "token", source, transport_mode=mode, named_devices=True)
        except UnifiedWorldConfigError:
            control.sendall(b"C")
            return
        closing = False

        def stop(signum, frame):
            nonlocal closing
            closing = True

        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, stop)
        with service:
            try:
                viewer = service.panel(*panel) if panel else nullcontext()
            except (OSError, ValueError):
                control.sendall(b"P")
                return
            with viewer:
                with Path("ready").open("x") as marker:
                    marker.write(_identity(Path("."), key) + " " + config)
                control.sendall(b"R")
                if control.recv(1) != b"K":
                    return
                control.close()
                while not closing and not Path("stop").exists():
                    time.sleep(0.1)


def _active(path, lease, command, requested):
    identity, _, config = _read(path / "ready").partition(" ")
    if identity != _identity(path, path.name) or not re.fullmatch("[0-9a-f]{64}", config):
        raise OSError("session identity changed")
    if command == "connect":
        return path / "lab.sock", _read(path / "token")
    if command == "start":
        if requested is not None and requested != config:
            raise _Error("SessionConflict", "Stop the current session or choose a different name.",
                         EXIT_VALIDATION_ERROR)
        return "already_running"
    (path / "stop").touch(mode=0o600, exist_ok=False)
    deadline = time.monotonic() + 30
    while not _available(lease):
        if time.monotonic() >= deadline:
            raise _Error("SessionStopTimeout", "The simulation is still stopping.")
        time.sleep(0.05)
    _clean(path)
    return "stopped"


def _operate(name, command, options=None):
    path = _location(name)
    root = path.parent
    root.mkdir(mode=0o700, exist_ok=True)
    source = mode = None
    if command == "start":
        if options.scenario is not None:
            source = str(Path(options.scenario).absolute())
        mode = options.transport_mode
    panel = (name, options.panel_port) if command == "start" and options.panel_port else None
    config = _digest((source, mode or DEFAULT_MODE, panel) if panel else (source, mode or DEFAULT_MODE))
    with _directory(root) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists() or path.is_symlink():
            with _directory(path) as lease:
                if not _available(lease):
                    return _active(path, lease, command, config if source or mode or panel else None)
                _clean(path)  # A crashed worker has released its directory lock.
        if command == "connect":
            option = "" if name == "default" else f" --session {name}"
            raise _Error("MissingServiceConfiguration", f"Run labdojo start{option} or use a host-assigned connection.")
        if command == "stop":
            return "already_stopped"
        path.mkdir(mode=0o700)
        with _directory(path) as lease:
            if not _available(lease):
                raise OSError("session directory in use")
            try:
                _launch(path, lease, source, mode, config, panel)
            except BaseException:
                _clean(path)
                raise
        return "started"


def main(argv):
    json_mode, args = client.extract_json_flag(argv)
    try:
        prefix = []
        if args[:1] == ["--session"]:
            prefix.append(_name(args[1] if len(args) > 1 else ""))
            args = args[2:]
        elif args and args[0].startswith("--session="):
            prefix.append(_name(args.pop(0).partition("=")[2]))
        lifecycle = args and args[0] in {"start", "stop"}
        if "LAB_SOCKET" in os.environ or "LAB_TOKEN_FILE" in os.environ:
            if lifecycle or prefix:
                raise _Error("AssignedConnection", "Use the assigned lab directly, without local session options.",
                             EXIT_VALIDATION_ERROR)
            return client.main(argv)
        if not lifecycle:
            name = prefix[0] if prefix else "default"
            return client.main((["--json"] if json_mode else []) + args,
                               local_connection=lambda: _operate(name, "connect"))
        name, options = _options(args[0], args[1:], prefix)
        status = _operate(name, args[0], options)
        result = {"session": name, "status": status}
        message = f"Local session {name} {status.replace('_', ' ')}."
        if options.panel_port:
            result["panel_url"] = f"http://127.0.0.1:{options.panel_port}/?view=pipetting"
            message += f"\nLive panel (local, non-blind) {result['panel_url']}"
        print(Receipt({"result": result}, 0).to_json() if json_mode else message)
        return 0
    except _Error as error:
        failure = error
    except (OSError, UnicodeError):
        failure = _Error("SessionUnavailable", "Cannot safely access the local session. Check its directory and permissions.")
    parameter = "session" if failure.code == EXIT_VALIDATION_ERROR else None
    if failure.error_id == "MissingServiceConfiguration":
        parameter = "connection"
    return client.local_failure(json_mode, failure.code, str(failure), error_id=failure.error_id,
                                message=str(failure), parameter=parameter, fix=None)


if __name__ == "__main__":
    _worker(int(sys.argv[1]), int(sys.argv[2]))
