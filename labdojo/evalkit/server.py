"""Run the trusted host in the isolated Harbor service, away from the agent."""

import hmac
import os
from pathlib import Path
import socketserver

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


def main():
    config = parse(Path("host.json").read_bytes())
    task = Task.load(read_files("task"), trust="task")
    trial = Trial(task, **config["options"], mode="harbor")
    if trial.identity["runtime"] != config["runtime"] or trial.identity["task_sha256"] != config["task"]:
        raise ValueError("unexpected sidecar runtime or task")

    class Agent(socketserver.StreamRequestHandler):
        def handle(self):
            self.connection.settimeout(5)
            try:
                line = self.rfile.readline(MAX_BYTES + 1)
                if len(line) > MAX_BYTES or not line.endswith(b"\n"):
                    raise ValueError("invalid input size")
                result = dispatch(trial, parse(line), config["token"], trust="task")
                data = canonical(result).encode()
            except Exception:
                # Never send Python exceptions or private state to the agent.
                data = b'{"ok":false,"error":"request rejected"}'
            self.wfile.write(data + b"\n")

    path = Path(SOCKET)
    if path.is_socket():
        path.unlink()
    with socketserver.UnixStreamServer(SOCKET, Agent) as server:
        os.chmod(SOCKET, 0o666)  # this socket alone is shared with the unprivileged client
        server.serve_forever()


if __name__ == "__main__":
    main()
