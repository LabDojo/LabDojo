"""Run the trusted host in the isolated Harbor service, away from the agent."""

import asyncio
from functools import partial
import hmac
import os
from pathlib import Path

from .client import READS, SOCKET, WRITES
from .engine import Trial
from .task import MAX_BYTES, Task, canonical, parse, read_files


def dispatch(trial, message, token, *, trust=None):
    if not isinstance(message, dict):
        raise ValueError("invalid request")
    op = message.get("op")
    if op == "verify":
        supplied = message.get("token")
        if not token or not isinstance(supplied, str) or not hmac.compare_digest(supplied, token):
            raise ValueError("host only")
        if trial.status == "open":
            trial.request({"op": "finish", "id": "host." + trial.identity["trial_id"]})
        record = trial.record()
        Trial.replay(record, trust=trust)
        return record
    if op in READS and set(message) == {"op"}:
        return trial.budget() if op == "budget" else trial.view()
    if op not in WRITES:
        raise ValueError("unsupported operation")
    return trial.request(message)


async def handle(reader, writer, *, trial, token, trust=None, timeout=5):
    """Allow other clients to proceed while a connection is reading or draining."""
    try:
        try:
            line = await asyncio.wait_for(reader.readline(), timeout)
            if len(line) > MAX_BYTES or not line.endswith(b"\n"):
                raise ValueError("invalid input size")
            # No await between dispatch and serialization. A transition is indivisible.
            result = dispatch(trial, parse(line), token, trust=trust)
            data = canonical(result).encode()
        except Exception:
            # Never send Python exceptions or private state to the agent.
            data = b'{"ok":false,"error":"request rejected"}'
        writer.write(data + b"\n")
        await asyncio.wait_for(writer.drain(), timeout)
    except (TimeoutError, ConnectionError):
        writer.transport.abort()
    finally:
        writer.close()


def host_trial(config, task):
    trial = Trial(task, **config["options"], mode="harbor")
    if trial.identity.get("profile_sha256") != config.get("profile_sha256"):
        raise ValueError("unexpected sidecar reader profile")
    if trial.identity["runtime"] != config["runtime"] or trial.identity["task_sha256"] != config["task"]:
        raise ValueError("unexpected sidecar runtime or task")
    return trial


async def serve():
    config = parse(Path("host.json").read_bytes())
    task = Task.load(read_files("task"), trust="task")
    trial = host_trial(config, task)
    callback = partial(handle, trial=trial, token=config["token"], trust="task")
    async with await asyncio.start_unix_server(callback, SOCKET, limit=MAX_BYTES) as server:
        os.chmod(SOCKET, 0o666)  # Only the socket is shared with the unprivileged client.
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(serve())
