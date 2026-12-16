"""Permission-restricted local Unix socket transport for cross-process read-only panel snapshots.

Allows a formal unified ``Session`` host process (Process A, optionally wrapping
``labdojo.cli.server.Service``) to expose committed public world snapshots to a
separate local panel HTTP process (Process B, ``labdojo.interfaces.serve_panel``)
without duplicating ``LabWorld``, without exposing host truth or ``[hidden]``
configuration, and without modifying CLI fingerprint files.

Security and protocol invariants:
1. Explicit opt-in only: no panel socket or token is created unless both
   ``panel_socket_path`` and ``panel_token_file`` are explicitly supplied.
2. Permission-restricted local transport: both the Unix domain socket and bearer
   token file are created with ``0600`` permissions (owner read/write only). The
   client refuses to use any socket or token file accessible by group or others.
3. Strict read-only JSON-lines allowlist: only ``{"token": ..., "op": "metadata"}``
   and ``{"token": ..., "op": "snapshot"}`` are accepted, verified with
   constant-time ``secrets.compare_digest``. Any mutation, truth, admin, or
   malformed request is rejected with sanitized public errors (zero token,
   hidden-config, or traceback echoes).
4. Lock-safe committed reads & pinned session identity: all host reads acquire
   ``session.lock`` and delegate snapshot capture to ``FormalWorldSessionSnapshotReader``.
   The client pins ``(endpoint_id, session_id, world_id, layout_id)`` during
   registration handshake and fails closed on disconnect, auth failure, or any
   subsequent session identity change.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from copy import deepcopy
import errno
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import socketserver
import stat
import sys
import threading
from typing import Any

from labdojo.cli.server import DEFAULT_CALLER_ID, Service
from labdojo.cli.session import DEFAULT_SCENARIO, Session
from labdojo.cli.unified_world import (
    UNIFIED_WORLD_BACKEND,
    UnifiedWorldConfigError,
    resolve_world_backend,
)
from labdojo.interfaces.panel_views import PanelSlotMappingError
from labdojo.interfaces.world_panel_routes import canonical_world_panel_bytes
from labdojo.interfaces.world_panel_session import (
    FormalWorldSessionSnapshotReader,
    extract_formal_session_public_metadata,
)


PANEL_TRANSPORT_PROTOCOL_VERSION = 1
SOCKET_MODE = 0o600
TOKEN_FILE_MODE = 0o600
DEFAULT_TIMEOUT_S = 5.0
MAX_REQUEST_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_TOKEN_FILE_BYTES = 4096
ALLOWED_REQUEST_KEYS = frozenset(("token", "op"))
ALLOWED_OPERATIONS = frozenset(("metadata", "snapshot"))

_SAFE_REMOTE_ERROR_MESSAGES: dict[str, str] = {
    "Unauthorized": "Remote panel snapshot service rejected authentication token",
    "UnsupportedOperation": "Remote panel snapshot service rejected unsupported operation",
    "SnapshotUnavailable": "Unable to read a committed public world snapshot",
    "WrongWorldBackend": "Remote session is not running the unified world backend",
    "InvalidProtocolMessage": "Remote panel snapshot protocol message was invalid",
    "SessionIdentityMismatch": "Remote panel snapshot session identity did not match expected session",
}


def _fail(error_id: str, message: str) -> PanelSlotMappingError:
    err = PanelSlotMappingError(error_id, message)
    err.__cause__ = None
    err.__context__ = None
    return err


def _require_nonempty_str(value: object, *, field: str, error_id: str = "InvalidSnapshot") -> str:
    if type(value) is not str or not value or value != value.strip():
        raise _fail(error_id, f"{field} must be a non-empty string without surrounding whitespace")
    return value


def _is_valid_ascii_token(value: str) -> bool:
    return bool(value) and value.isascii() and all(33 <= ord(ch) <= 126 for ch in value)


def _path_entry_key(path: Path) -> Path:
    return path.parent.resolve(strict=False) / path.name


def _ensure_distinct_paths(endpoints: list[tuple[str, Path]]) -> None:
    seen_entry: dict[Path, str] = {}
    seen_resolved: dict[Path, str] = {}
    for label, path in endpoints:
        entry_key = _path_entry_key(path)
        resolved_key = path.resolve(strict=False)
        if entry_key in seen_entry:
            other = seen_entry[entry_key]
            raise _fail("InvalidTransportConfig", f"{label} must be distinct from {other}")
        if resolved_key in seen_resolved:
            other = seen_resolved[resolved_key]
            raise _fail("InvalidTransportConfig", f"{label} must be distinct from {other}")
        seen_entry[entry_key] = label
        seen_resolved[resolved_key] = label


def _path_exists_any(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _assert_path_absent(path: Path, *, label: str) -> None:
    try:
        path.lstat()
    except FileNotFoundError:
        return
    except OSError:
        raise _fail("TransportBindFailed", f"Unable to inspect {label} path") from None
    raise _fail("TransportPathExists", f"{label} path already exists")


def _write_token_file_exclusive(path: Path, token: str) -> None:
    if not _is_valid_ascii_token(token):
        raise _fail("InvalidTransportConfig", "Panel snapshot token must be a single non-empty ASCII token")
    _assert_path_absent(path, label="Panel snapshot token file")
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags, TOKEN_FILE_MODE)
    except FileExistsError:
        raise _fail("TransportPathExists", "Panel snapshot token file path already exists") from None
    except OSError:
        raise _fail("TransportBindFailed", "Unable to create 0600 panel snapshot token file") from None
    fd_closed = False
    try:
        os.fchmod(fd, TOKEN_FILE_MODE)
        with os.fdopen(fd, "wb") as handle:
            fd_closed = True
            handle.write(token.encode("ascii") + b"\n")
            handle.flush()
    except Exception:
        if not fd_closed:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise _fail("TransportBindFailed", "Unable to write 0600 panel snapshot token file") from None


def _read_token_file(path: Path) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(path), flags)
    except FileNotFoundError:
        raise _fail("MissingBinding", "Panel snapshot token file was not found") from None
    except OSError as exc:
        if exc.errno in (errno.ELOOP, getattr(errno, "EMLINK", -1)):
            raise _fail("InsecureTransportPermissions", "Panel snapshot token file must not be a symlink") from None
        raise _fail("InvalidTransportConfig", "Unable to open panel snapshot token file") from None

    chunks = bytearray()
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise _fail("InvalidTransportConfig", "Panel snapshot token path must be a regular file")
        if st.st_uid != os.geteuid():
            raise _fail("InsecureTransportPermissions", "Panel snapshot token file must be owned by the current user")
        if stat.S_IMODE(st.st_mode) & 0o077:
            raise _fail(
                "InsecureTransportPermissions",
                "Panel snapshot token file must not be accessible by group or others (expected 0600)",
            )
        while len(chunks) <= MAX_TOKEN_FILE_BYTES:
            chunk = os.read(fd, MAX_TOKEN_FILE_BYTES + 1 - len(chunks))
            if not chunk:
                break
            chunks.extend(chunk)
    except PanelSlotMappingError:
        raise
    except OSError:
        raise _fail("InvalidTransportConfig", "Unable to read panel snapshot token file") from None
    finally:
        os.close(fd)

    if len(chunks) > MAX_TOKEN_FILE_BYTES:
        raise _fail("InvalidTransportConfig", "Panel snapshot token file exceeds maximum size")
    try:
        raw = chunks.decode("ascii")
    except UnicodeDecodeError:
        raise _fail("InvalidTransportConfig", "Panel snapshot token file must contain ASCII text") from None
    token = raw.strip()
    if not _is_valid_ascii_token(token):
        raise _fail("InvalidTransportConfig", "Panel snapshot token file must contain a single non-empty ASCII token")
    return token


def _validate_socket_path(path: Path, *, missing_error_id: str = "SnapshotUnavailable") -> None:
    try:
        st = path.lstat()
    except FileNotFoundError:
        raise _fail(missing_error_id, "Panel snapshot socket was not found") from None
    except OSError:
        raise _fail("InvalidTransportConfig", "Unable to inspect panel snapshot socket") from None
    if stat.S_ISLNK(st.st_mode):
        raise _fail("InsecureTransportPermissions", "Panel snapshot socket path must not be a symlink")
    if not stat.S_ISSOCK(st.st_mode):
        raise _fail("InvalidTransportConfig", "Panel snapshot path is not a Unix domain socket")
    if st.st_uid != os.geteuid():
        raise _fail("InsecureTransportPermissions", "Panel snapshot socket must be owned by the current user")
    if stat.S_IMODE(st.st_mode) & 0o077:
        raise _fail(
            "InsecureTransportPermissions",
            "Panel snapshot socket must not be accessible by group or others (expected 0600)",
        )


def _error_payload(error_id: str, message: str) -> dict[str, Any]:
    return {
        "ok": False,
        "protocol_version": PANEL_TRANSPORT_PROTOCOL_VERSION,
        "error_id": error_id,
        "error": message,
    }


class _UnixPanelSnapshotServer(socketserver.ThreadingUnixStreamServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, socket_path: str, owner: FormalWorldPanelSnapshotServer) -> None:
        self.owner = owner
        super().__init__(socket_path, _PanelSnapshotRequestHandler, bind_and_activate=False)
        self.server_bind()
        self.server_activate()

    def server_bind(self) -> None:
        path = Path(self.server_address)
        _assert_path_absent(path, label="Panel snapshot socket")
        path.parent.mkdir(parents=True, exist_ok=True)
        old_umask = os.umask(0o177)
        try:
            super().server_bind()
            self.owner._created_socket_file = True
            os.chmod(path, SOCKET_MODE)
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                raise FileExistsError("panel socket path already exists") from None
            raise
        finally:
            os.umask(old_umask)


class _PanelSnapshotRequestHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        owner: FormalWorldPanelSnapshotServer = self.server.owner  # type: ignore[attr-defined]
        self.connection.settimeout(DEFAULT_TIMEOUT_S)
        try:
            raw_line = self.rfile.readline(MAX_REQUEST_BYTES + 1)
        except OSError:
            return
        if not raw_line:
            return
        if len(raw_line) > MAX_REQUEST_BYTES or not raw_line.endswith(b"\n"):
            response = _error_payload(
                "InvalidProtocolMessage",
                "Panel snapshot request must be a single newline-terminated JSON object within size limits",
            )
            self._send(response)
            return
        try:
            response = owner.handle_raw_line(raw_line)
        except Exception:
            response = _error_payload("SnapshotUnavailable", "Unable to read a committed public world snapshot")
        self._send(response)

    def _send(self, response: Mapping[str, Any]) -> bool:
        try:
            encoded = canonical_world_panel_bytes(response) + b"\n"
            if self.wfile.write(encoded) != len(encoded):
                return False
            self.wfile.flush()
            return True
        except OSError:
            return False


class FormalWorldPanelSnapshotServer:
    """Host-side 0600 Unix socket read-only snapshot endpoint bound to ONE live unified ``Session``.

    All snapshot reads acquire ``session.lock`` and reuse ``FormalWorldSessionSnapshotReader``.
    Never mutates ``Session``, never duplicates ``LabWorld``, and never exposes host truth,
    ``[hidden]`` configuration, tokens, or raw tracebacks.
    """

    def __init__(
        self,
        session: Session,
        socket_path: str | Path,
        token_file: str | Path,
        *,
        token: str | None = None,
    ) -> None:
        # Fail-closed validation BEFORE touching socket or token files on disk.
        self._reader = FormalWorldSessionSnapshotReader(session)
        metadata, _ = extract_formal_session_public_metadata(session)
        self._session = session
        self._session_id = str(metadata["session_id"])
        self._socket_path = Path(socket_path)
        self._token_file = Path(token_file)
        _ensure_distinct_paths([
            ("panel_socket_path", self._socket_path),
            ("panel_token_file", self._token_file),
        ])
        if token is not None:
            resolved_token = _require_nonempty_str(token, field="token", error_id="InvalidTransportConfig")
            if not _is_valid_ascii_token(resolved_token):
                raise _fail("InvalidTransportConfig", "Panel snapshot token must be a single non-empty ASCII token")
            self._token = resolved_token
        else:
            self._token = secrets.token_hex(32)
        self._token_bytes = self._token.encode("ascii")
        self._endpoint_id = secrets.token_hex(16)
        self._created_token_file = False
        self._created_socket_file = False

        # Refuse pre-existing panel endpoints before creating any file on disk.
        _assert_path_absent(self._socket_path, label="Panel snapshot socket")
        _assert_path_absent(self._token_file, label="Panel snapshot token file")

        _write_token_file_exclusive(self._token_file, self._token)
        self._created_token_file = True
        try:
            self._server = _UnixPanelSnapshotServer(str(self._socket_path), self)
            self._created_socket_file = True
        except PanelSlotMappingError:
            self._cleanup_created_files()
            raise
        except FileExistsError:
            self._cleanup_created_files()
            raise _fail("TransportPathExists", "Panel snapshot socket path already exists") from None
        except OSError:
            self._cleanup_created_files()
            raise _fail("TransportBindFailed", "Unable to bind 0600 panel snapshot Unix socket") from None

        self._thread: threading.Thread | None = None
        self._lifecycle = threading.Condition()
        self._active_requests = 0
        self._serving = False
        self._closing = False
        self._closed = False

    def _cleanup_created_files(self) -> None:
        if self._created_socket_file:
            self._created_socket_file = False
            try:
                self._socket_path.unlink(missing_ok=True)
            except OSError:
                pass
        if self._created_token_file:
            self._created_token_file = False
            try:
                self._token_file.unlink(missing_ok=True)
            except OSError:
                pass

    def _verify_token(self, token: object) -> bool:
        if type(token) is not str or not _is_valid_ascii_token(token):
            return False
        try:
            candidate = token.encode("ascii")
        except UnicodeEncodeError:
            return False
        return secrets.compare_digest(candidate, self._token_bytes)

    def __repr__(self) -> str:
        return (
            f"FormalWorldPanelSnapshotServer(session_id={self._session_id!r}, "
            f"endpoint_id={self._endpoint_id!r}, socket_path={str(self._socket_path)!r})"
        )

    @property
    def socket_path(self) -> Path:
        return self._socket_path

    @property
    def token_file(self) -> Path:
        return self._token_file

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def endpoint_id(self) -> str:
        return self._endpoint_id

    def handle_raw_line(self, raw_line: bytes) -> dict[str, Any]:
        try:
            text = raw_line.decode("utf-8")
            message = json.loads(text)
        except (UnicodeDecodeError, ValueError):
            return _error_payload("InvalidProtocolMessage", "Request must be a single valid UTF-8 JSON object")
        return self.handle_request(message)

    def handle_request(self, message: object) -> dict[str, Any]:
        if not isinstance(message, dict):
            return _error_payload("InvalidProtocolMessage", "Request payload must be a JSON object")
        token = message.get("token")
        if not self._verify_token(token):
            return _error_payload("Unauthorized", "Invalid or missing panel snapshot token")
        extra_keys = set(message.keys()) - ALLOWED_REQUEST_KEYS
        if extra_keys:
            return _error_payload("UnsupportedOperation", "Unsupported field in read-only panel snapshot request")
        op = message.get("op")
        if type(op) is not str or op not in ALLOWED_OPERATIONS:
            return _error_payload(
                "UnsupportedOperation",
                "Only read-only public 'metadata' and 'snapshot' operations are permitted",
            )

        with self._lifecycle:
            if self._closing:
                return _error_payload("SnapshotUnavailable", "Panel snapshot service is shutting down")
            self._active_requests += 1

        try:
            if op == "metadata":
                return self._handle_metadata()
            return self._handle_snapshot()
        except Exception:
            return _error_payload("SnapshotUnavailable", "Unable to read a committed public world snapshot")
        finally:
            with self._lifecycle:
                self._active_requests -= 1
                self._lifecycle.notify_all()

    def _handle_metadata(self) -> dict[str, Any]:
        metadata, initial_inspect = extract_formal_session_public_metadata(self._session)
        return {
            "ok": True,
            "protocol_version": PANEL_TRANSPORT_PROTOCOL_VERSION,
            "endpoint_id": self._endpoint_id,
            "metadata": metadata,
            "world_inspect": initial_inspect,
        }

    def _handle_snapshot(self) -> dict[str, Any]:
        with self._session.lock:
            snapshot = self._reader.inspect()
            us = getattr(self._session, "unified_session", None)
            if us is None:
                return _error_payload("SnapshotUnavailable", "Unable to read a committed public world snapshot")
            session_id = _require_nonempty_str(getattr(self._session, "session_id", None), field="session_id")
            layout_id = _require_nonempty_str(getattr(us, "layout_id", None), field="layout_id")
            world_id = _require_nonempty_str(snapshot.get("world_id"), field="world_id")
        return {
            "ok": True,
            "protocol_version": PANEL_TRANSPORT_PROTOCOL_VERSION,
            "endpoint_id": self._endpoint_id,
            "session_id": session_id,
            "world_id": world_id,
            "layout_id": layout_id,
            "world_inspect": snapshot,
        }

    def serve_forever(self) -> None:
        with self._lifecycle:
            if self._closing or self._serving:
                return
            self._serving = True
        try:
            self._server.serve_forever(poll_interval=0.05)
        finally:
            with self._lifecycle:
                self._serving = False

    def start_in_thread(self) -> threading.Thread:
        with self._lifecycle:
            if self._closing:
                raise RuntimeError("Panel snapshot server is closing or closed")
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self.serve_forever,
                    name="world-panel-snapshot-server",
                    daemon=True,
                )
                self._thread.start()
            return self._thread

    def shutdown(self) -> None:
        with self._lifecycle:
            if self._closing:
                self._lifecycle.wait_for(lambda: self._closed)
                return
            self._closing = True
            serving = self._serving
            thread = self._thread
        try:
            if serving:
                self._server.shutdown()
            self._server.server_close()
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=5.0)
        finally:
            try:
                with self._lifecycle:
                    self._lifecycle.wait_for(lambda: self._active_requests == 0)
            finally:
                try:
                    self._cleanup_created_files()
                finally:
                    with self._lifecycle:
                        self._closed = True
                        self._lifecycle.notify_all()

    def __enter__(self) -> FormalWorldPanelSnapshotServer:
        self.start_in_thread()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.shutdown()


class RemoteFormalWorldSessionReader:
    """Panel-process read-only snapshot reader connected over a 0600 local Unix socket.

    Loads the bearer token once at initialization, validates socket/token permissions,
    pins ``(endpoint_id, session_id, world_id, layout_id)`` during ``handshake()``, and
    verifies pinned identity on every ``inspect()`` call. Fails closed on disconnect,
    authentication refusal, malformed response, or session identity mismatch.
    """

    def __init__(
        self,
        socket_path: str | Path,
        token_file: str | Path,
        *,
        expected_session_id: str | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        if socket_path is None or token_file is None:
            raise _fail("MissingBinding", "Both panel_socket and panel_token_file are required")
        if type(timeout_s) not in (int, float) or timeout_s <= 0:
            raise _fail("InvalidTransportConfig", "timeout_s must be a positive number")
        self._socket_path = Path(socket_path)
        self._token_file = Path(token_file)
        self._timeout_s = float(timeout_s)
        self._expected_session_id = (
            _require_nonempty_str(expected_session_id, field="expected_session_id", error_id="InvalidPortSpec")
            if expected_session_id is not None
            else None
        )
        # Validate permissions and load bearer token fail-closed before connecting.
        self._token = _read_token_file(self._token_file)
        _validate_socket_path(self._socket_path, missing_error_id="MissingBinding")
        self._lock = threading.Lock()
        self._pinned_endpoint_id: str | None = None
        self._pinned_identity: dict[str, Any] | None = None

    def __repr__(self) -> str:
        sid = self._pinned_identity.get("session_id") if self._pinned_identity else None
        return f"RemoteFormalWorldSessionReader(session_id={sid!r}, socket_path={str(self._socket_path)!r})"

    def _send_op(self, op: str, *, missing_error_id: str = "SnapshotUnavailable") -> dict[str, Any]:
        _validate_socket_path(self._socket_path, missing_error_id=missing_error_id)
        wire = canonical_world_panel_bytes({"op": op, "token": self._token}) + b"\n"
        raw_line: bytes | None = None
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self._timeout_s)
        try:
            sock.connect(str(self._socket_path))
            sock.sendall(wire)
            chunks = bytearray()
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.extend(chunk)
                if b"\n" in chunk:
                    break
                if len(chunks) > MAX_RESPONSE_BYTES:
                    chunks.clear()
                    break
            if chunks and b"\n" in chunks:
                raw_line = bytes(chunks).split(b"\n", 1)[0]
        except OSError:
            raw_line = None
        finally:
            try:
                sock.close()
            except OSError:
                pass
        if raw_line is None:
            raise _fail("SnapshotUnavailable", "Unable to read a committed public world snapshot")

        parsed: Any = None
        try:
            parsed = json.loads(raw_line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            parsed = None
        if not isinstance(parsed, dict):
            raise _fail("SnapshotUnavailable", "Unable to read a committed public world snapshot")
        if parsed.get("protocol_version") != PANEL_TRANSPORT_PROTOCOL_VERSION:
            raise _fail("SnapshotUnavailable", "Unsupported panel snapshot transport protocol version")
        if parsed.get("ok") is not True:
            raw_err_id = parsed.get("error_id")
            if type(raw_err_id) is str and raw_err_id in _SAFE_REMOTE_ERROR_MESSAGES:
                raise _fail(raw_err_id, _SAFE_REMOTE_ERROR_MESSAGES[raw_err_id])
            raise _fail("SnapshotUnavailable", "Unable to read a committed public world snapshot")
        return parsed

    def handshake(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """Fetch and pin remote public session metadata and initial committed snapshot."""
        with self._lock:
            resp = self._send_op("metadata", missing_error_id="MissingBinding")
            endpoint_id = _require_nonempty_str(resp.get("endpoint_id"), field="endpoint_id")
            metadata = resp.get("metadata")
            world_inspect = resp.get("world_inspect")
            if not isinstance(metadata, Mapping) or not isinstance(world_inspect, Mapping):
                raise _fail("InvalidSnapshot", "Remote metadata response is malformed")
            if metadata.get("world_backend") != UNIFIED_WORLD_BACKEND:
                raise _fail("WrongWorldBackend", "Remote session is not running the unified world backend")
            session_id = _require_nonempty_str(metadata.get("session_id"), field="session_id")
            world_id = _require_nonempty_str(metadata.get("world_id"), field="world_id")
            layout_id = _require_nonempty_str(metadata.get("layout_id"), field="layout_id")
            task_id = _require_nonempty_str(metadata.get("task_id"), field="task_id")
            task_version = metadata.get("task_version")
            if type(task_version) is not int or task_version < 1:
                raise _fail("InvalidSnapshot", "Remote session task_version must be a positive integer")
            if world_inspect.get("world_id") != world_id:
                raise _fail("SessionIdentityMismatch", "Remote metadata world_id disagrees with initial snapshot")
            if self._expected_session_id is not None and session_id != self._expected_session_id:
                raise _fail(
                    "SessionIdentityMismatch",
                    "Remote formal world session_id disagrees with expected session_id",
                )
            self._pinned_endpoint_id = endpoint_id
            self._pinned_identity = {
                "session_id": session_id,
                "world_id": world_id,
                "layout_id": layout_id,
                "task_id": task_id,
                "task_version": task_version,
                "world_backend": UNIFIED_WORLD_BACKEND,
                "transport": "unix_socket",
            }
            return deepcopy(dict(metadata)), deepcopy(dict(world_inspect))

    def session_identity(self) -> dict[str, Any]:
        with self._lock:
            if self._pinned_identity is None:
                raise _fail("SnapshotUnavailable", "Remote formal world session has not completed handshake")
            return deepcopy(self._pinned_identity)

    def inspect(self) -> dict[str, Any]:
        with self._lock:
            pinned_ident = self._pinned_identity
            pinned_ep = self._pinned_endpoint_id
        if pinned_ident is None or pinned_ep is None:
            raise _fail("SnapshotUnavailable", "Remote formal world session has not completed handshake")
        resp = self._send_op("snapshot", missing_error_id="SnapshotUnavailable")
        if (
            resp.get("endpoint_id") != pinned_ep
            or resp.get("session_id") != pinned_ident["session_id"]
            or resp.get("world_id") != pinned_ident["world_id"]
            or resp.get("layout_id") != pinned_ident["layout_id"]
        ):
            raise _fail(
                "SessionIdentityMismatch",
                "Remote panel snapshot session identity changed unexpectedly",
            )
        world_inspect = resp.get("world_inspect")
        if not isinstance(world_inspect, Mapping) or world_inspect.get("world_id") != pinned_ident["world_id"]:
            raise _fail(
                "SessionIdentityMismatch",
                "Remote panel snapshot world_id disagrees with pinned session identity",
            )
        return deepcopy(dict(world_inspect))


def _sanitize_host_build_error(exc: UnifiedWorldConfigError) -> tuple[str, str]:
    msg = exc.message
    if exc.error_id == "MissingConfig" and "file not found:" in msg:
        msg = "Referenced formal unified configuration file was not found"
    return exc.error_id, msg


class FormalWorldPanelHost:
    """Host wrapper combining ``labdojo.cli.server.Service`` and optional read-only panel snapshot socket.

    Both sockets share ONE live ``Session`` / ``LabWorld`` inside the host process. Default
    construction without ``panel_socket_path`` / ``panel_token_file`` does not create any
    panel socket or token file and preserves legacy CLI service behavior.
    """

    def __init__(
        self,
        socket_path: str | Path,
        token_file: str | Path,
        scenario: str | Path = DEFAULT_SCENARIO,
        *,
        panel_socket_path: str | Path | None = None,
        panel_token_file: str | Path | None = None,
        caller_id: str = DEFAULT_CALLER_ID,
        session: Session | None = None,
        session_id: str | None = None,
        allow_mcp: bool = False,
    ) -> None:
        if (panel_socket_path is None) != (panel_token_file is None):
            raise _fail(
                "MissingBinding",
                "Cross-process panel snapshot opt-in requires both --panel-socket and --panel-token-file",
            )
        cli_sock = Path(socket_path)
        cli_tok = Path(token_file)
        if panel_socket_path is not None and panel_token_file is not None:
            p_sock = Path(panel_socket_path)
            p_tok = Path(panel_token_file)
            _ensure_distinct_paths([
                ("socket_path", cli_sock),
                ("token_file", cli_tok),
                ("panel_socket_path", p_sock),
                ("panel_token_file", p_tok),
            ])
            _assert_path_absent(p_sock, label="Panel snapshot socket")
            _assert_path_absent(p_tok, label="Panel snapshot token file")
            if session is None:
                sc_path = Path(scenario)
                if not sc_path.is_file():
                    raise _fail("MissingConfig", "Explicit formal unified scenario file was not found")
                backend_err: tuple[str, str] | None = None
                backend_val: str | None = None
                try:
                    backend_val = resolve_world_backend(sc_path).backend
                except UnifiedWorldConfigError as exc:
                    backend_err = _sanitize_host_build_error(exc)
                except Exception:
                    backend_err = ("InvalidConfig", "Unable to parse formal unified scenario configuration")
                if backend_err is not None:
                    raise _fail(backend_err[0], backend_err[1])
                if backend_val != UNIFIED_WORLD_BACKEND:
                    raise _fail(
                        "WrongWorldBackend",
                        "Cross-process panel snapshot opt-in requires a scenario declaring [public].world = 'unified'",
                    )
        else:
            _ensure_distinct_paths([
                ("socket_path", cli_sock),
                ("token_file", cli_tok),
            ])

        owned_session = session
        if owned_session is None:
            sc_path = Path(scenario)
            build_err: tuple[str, str] | None = None
            try:
                owned_session = Session(sc_path, session_id=session_id)
            except UnifiedWorldConfigError as exc:
                build_err = _sanitize_host_build_error(exc)
            except Exception:
                build_err = ("InvalidConfig", "Unable to build formal Session from supplied scenario")
            if build_err is not None or owned_session is None:
                err_id, err_msg = build_err or ("InvalidConfig", "Unable to build formal Session")
                raise _fail(err_id, err_msg)

        cli_tok_existed_before = _path_exists_any(cli_tok)
        self._cli_token_file = cli_tok
        self._created_cli_token_file = False
        try:
            self.service = Service(
                cli_sock,
                cli_tok,
                scenario,
                caller_id=caller_id,
                session=owned_session,
                allow_mcp=allow_mcp,
            )
        except Exception:
            if not cli_tok_existed_before:
                try:
                    cli_tok.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        self._created_cli_token_file = not cli_tok_existed_before
        self.panel_server: FormalWorldPanelSnapshotServer | None = None
        if panel_socket_path is not None and panel_token_file is not None:
            try:
                self.panel_server = FormalWorldPanelSnapshotServer(
                    self.service.session,
                    panel_socket_path,
                    panel_token_file,
                )
            except Exception:
                self.service.shutdown()
                if self._created_cli_token_file:
                    self._created_cli_token_file = False
                    try:
                        self._cli_token_file.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise

    @property
    def session(self) -> Session:
        return self.service.session

    def ready_metadata(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ready": True,
            "session_id": self.service.session.session_id,
            "world_backend": getattr(self.service.session, "world_backend", None),
            "panel_enabled": self.panel_server is not None,
        }
        if self.panel_server is not None:
            with self.service.session.lock:
                snap = self.panel_server._reader.inspect()
                payload["world_id"] = snap.get("world_id")
                payload["layout_id"] = getattr(self.service.session.unified_session, "layout_id", None)
        return payload

    def start_in_thread(self) -> tuple[threading.Thread, threading.Thread | None]:
        panel_thread = self.panel_server.start_in_thread() if self.panel_server is not None else None
        cli_thread = self.service.start_in_thread()
        return cli_thread, panel_thread

    def serve_forever(self) -> None:
        if self.panel_server is not None:
            self.panel_server.start_in_thread()
        self.service.serve_forever()

    def shutdown(self) -> None:
        try:
            if self.panel_server is not None:
                self.panel_server.shutdown()
        finally:
            try:
                self.service.shutdown()
            finally:
                if self._created_cli_token_file:
                    self._created_cli_token_file = False
                    try:
                        self._cli_token_file.unlink(missing_ok=True)
                    except OSError:
                        pass

    def __enter__(self) -> FormalWorldPanelHost:
        self.start_in_thread()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.shutdown()


def build_host_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -B -m labdojo.interfaces.world_panel_transport",
        description="Run a LabDojo formal Session host with optional 0600 read-only panel snapshot socket.",
    )
    parser.add_argument("--socket", required=True, help="CLI Unix domain socket path (created with 0600 permissions).")
    parser.add_argument("--token-file", required=True, help="Path to write the generated 0600 CLI agent token file.")
    parser.add_argument("--allow-mcp", action="store_true", help="Enable the development MCP interface on CLI socket.")
    parser.add_argument(
        "--scenario",
        default=str(DEFAULT_SCENARIO),
        help="Path to the scenario TOML file (default: preview.toml).",
    )
    parser.add_argument(
        "--session-id",
        default=None,
        help="Optional explicit public session_id for the host Session.",
    )
    parser.add_argument(
        "--panel-socket",
        default=None,
        help="Explicit opt-in: 0600 Unix domain socket path for read-only committed public panel snapshots.",
    )
    parser.add_argument(
        "--panel-token-file",
        default=None,
        help="Explicit opt-in: path to write the generated 0600 panel snapshot bearer token file.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_host_argument_parser()
    args = parser.parse_args(argv)
    try:
        host = FormalWorldPanelHost(
            args.socket,
            args.token_file,
            args.scenario,
            panel_socket_path=args.panel_socket,
            panel_token_file=args.panel_token_file,
            session_id=args.session_id,
            allow_mcp=args.allow_mcp,
        )
    except PanelSlotMappingError as exc:
        parser.exit(2, f"World panel host rejected [{exc.error_id}]: {exc}\n")

    def _stop(_signum: int, _frame: Any) -> None:
        threading.Thread(target=host.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        if host.panel_server is not None:
            host.panel_server.start_in_thread()
        print(canonical_world_panel_bytes(host.ready_metadata()).decode("utf-8"), flush=True)
        host.service.serve_forever()
    finally:
        host.shutdown()
    return 0


__all__ = [
    "ALLOWED_OPERATIONS",
    "ALLOWED_REQUEST_KEYS",
    "DEFAULT_TIMEOUT_S",
    "FormalWorldPanelHost",
    "FormalWorldPanelSnapshotServer",
    "MAX_REQUEST_BYTES",
    "MAX_RESPONSE_BYTES",
    "MAX_TOKEN_FILE_BYTES",
    "PANEL_TRANSPORT_PROTOCOL_VERSION",
    "RemoteFormalWorldSessionReader",
    "SOCKET_MODE",
    "TOKEN_FILE_MODE",
    "build_host_argument_parser",
    "main",
]


if __name__ == "__main__":
    raise SystemExit(main())
