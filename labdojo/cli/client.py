"""薄客户端：将命令行参数经 Unix socket 发往会话服务并渲染回执。

连接信息从环境变量 LAB_SOCKET 和 LAB_TOKEN_FILE 读取。
遇到 batch FILE 时读取文件全文并改写为 batch --text <全文>，其余 argv 原样透传。
"""

from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path
import socket
import sys
from typing import Literal

from .receipt import (
    EXIT_COMMUNICATION_ERROR,
    EXIT_VALIDATION_ERROR,
    Receipt,
    canonical_json,
)


DEFAULT_TIMEOUT_S = 30.0
MAX_RESPONSE_BYTES = 32 * 1024 * 1024
_VALUE_GLOBAL_FLAGS = frozenset(("--request-id",))
_BOOL_GLOBAL_FLAGS = frozenset(("--dry-run",))


def _extract_json_flag(argv: list[str]) -> tuple[bool, list[str]]:
    """提取顶层 --json 输出开关，保留其余参数顺序不变。"""
    json_mode = False
    remaining: list[str] = []
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--json":
            json_mode = True
            index += 1
            continue
        remaining.append(token)
        # 避免误碰紧跟在 --args / --answer / --text / --request-id 后的值
        if token in ("--args", "--answer", "--text", "--request-id") and index + 1 < len(argv):
            remaining.append(argv[index + 1])
            index += 2
            continue
        index += 1
    return json_mode, remaining


def _find_command_index(argv: list[str]) -> int | None:
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in _BOOL_GLOBAL_FLAGS:
            index += 1
            continue
        if token in _VALUE_GLOBAL_FLAGS:
            index += 2
            continue
        return index
    return None


def rewrite_batch_argv(argv: list[str]) -> list[str]:
    """遇到 batch FILE 时读取文件全文，改为 batch --text <全文>，其余参数原样保留。"""
    cmd_index = _find_command_index(argv)
    if cmd_index is None or argv[cmd_index] != "batch":
        return list(argv)

    tail = argv[cmd_index + 1 :]
    if "--text" in tail:
        return list(argv)

    index = 0
    while index < len(tail):
        token = tail[index]
        if token in _BOOL_GLOBAL_FLAGS:
            index += 1
            continue
        if token in _VALUE_GLOBAL_FLAGS:
            index += 2
            continue
        if token.startswith("--"):
            # 未知选项留给核心解析，避免在客户端重新定义命令语义
            return list(argv)
        file_path = Path(token)
        content = file_path.read_bytes().decode("utf-8")
        return [*argv[: cmd_index + 1], *tail[:index], "--text", content, *tail[index + 1 :]]
    return list(argv)


def send_request(
    socket_path: str | Path,
    token: str,
    argv: list[str],
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    files: dict[str, str] | None = None,
    interface: Literal["cli", "mcp"] = "cli",
    publish: Callable[[dict, int], bool] | None = None,
) -> tuple[dict, int]:
    """向会话服务发送请求。共享 MCP 可在 stdio 写出后确认当前回执。"""
    request: dict[str, object] = {"token": token, "argv": argv}
    if interface != "cli":
        request["interface"] = interface
    if files is not None:
        request["files"] = files
    if publish is not None:
        request["confirm_delivery"] = True
    wire = (canonical_json(request) + "\n").encode("utf-8")

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout_s)
    try:
        sock.connect(str(socket_path))
        sock.sendall(wire)
        response = _read_response(sock)
        delivery_id = response.get("delivery_id")
        if publish is not None and isinstance(delivery_id, str):
            written = publish(response["receipt"], response["exit_code"])
            ack = canonical_json({"delivery_id": delivery_id, "written": written}) + "\n"
            try:
                sock.sendall(ack.encode("utf-8"))
            except OSError:
                # The host records a missing acknowledgment. The stdio write
                # has already been attempted and must not be repeated here.
                pass
        return response["receipt"], response["exit_code"]
    finally:
        sock.close()


def _read_response(sock: socket.socket) -> dict:
    chunks = bytearray()
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            break
        chunks.extend(chunk)
        if b"\n" in chunk:
            break
        if len(chunks) > MAX_RESPONSE_BYTES:
            raise OSError("response exceeds maximum size")
    if not chunks:
        raise ConnectionError("session service closed the connection without a response")
    if b"\n" not in chunks:
        raise ConnectionError("session service closed the connection before completing the response frame")
    line = bytes(chunks).split(b"\n", 1)[0]
    try:
        response = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("session service returned invalid JSON") from exc

    if (
        not isinstance(response, dict)
        or not isinstance(response.get("receipt"), dict)
        or type(response.get("exit_code")) is not int
    ):
        raise ValueError("session service returned a malformed response")
    return response


def read_token(token_file: str | Path) -> str:
    return Path(token_file).read_text(encoding="utf-8").strip()


def _local_receipt(exit_code, *, error_id, message, fix, parameter=None):
    error = {
        "class": "ValidationError" if parameter is not None else "FrameworkError",
        "error_id": error_id,
        "parameter": parameter,
        "message": message,
        "fix": fix,
    }
    return Receipt({"request_id": None, "time_s": None, "error": error,
                    "side_effects": None, "state_after": None}, exit_code)


def batch_file_error() -> Receipt:
    """Same local receipt for the CLI and SDK, without exposing a file path."""
    return _local_receipt(
        EXIT_VALIDATION_ERROR, error_id="BatchFileUnreadable", parameter="file",
        message="Cannot read the batch file as UTF-8.", fix="provide a readable UTF-8 batch file",
    )


def _local_failure(json_mode, exit_code, stderr, **fields):
    if json_mode:
        print(_local_receipt(exit_code, **fields).to_json())
    else:
        print(stderr, file=sys.stderr)
    return exit_code


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    json_mode, forwarded = _extract_json_flag(raw_argv)

    try:
        forwarded = rewrite_batch_argv(forwarded)
    except (OSError, ValueError) as exc:
        if json_mode:
            print(batch_file_error().to_json())
        else:
            print(f"Cannot read batch file: {exc}", file=sys.stderr)
        return EXIT_VALIDATION_ERROR

    socket_path = os.environ.get("LAB_SOCKET", "").strip()
    token_file = os.environ.get("LAB_TOKEN_FILE", "").strip()
    if not socket_path or not token_file:
        message = "LAB_SOCKET and LAB_TOKEN_FILE must be set to reach the session service."
        return _local_failure(json_mode, EXIT_COMMUNICATION_ERROR, message,
                              error_id="MissingServiceConfiguration", parameter="connection",
                              message=message, fix="set LAB_SOCKET and LAB_TOKEN_FILE")

    try:
        token = read_token(token_file)
    except (OSError, UnicodeDecodeError) as exc:
        return _local_failure(json_mode, EXIT_COMMUNICATION_ERROR, f"Cannot read LAB_TOKEN_FILE: {exc}",
                              error_id="TokenFileUnreadable", parameter="LAB_TOKEN_FILE",
                              message="Cannot read LAB_TOKEN_FILE as UTF-8.", fix="provide a readable session token file")

    try:
        receipt_dict, exit_code = send_request(socket_path, token, forwarded)
    except (OSError, TimeoutError, ConnectionError, ValueError) as exc:
        return _local_failure(json_mode, EXIT_COMMUNICATION_ERROR, f"Failed to communicate with session service: {exc}",
                              error_id="ServiceCommunicationFailed", message="Failed to communicate with session service.",
                              fix="check the session service and its connection settings")

    receipt = Receipt(receipt_dict, exit_code)
    if json_mode:
        print(receipt.to_json())
    else:
        print(receipt.to_text())
    return receipt.exit_code


if __name__ == "__main__":
    sys.exit(main())
