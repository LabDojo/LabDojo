"""Export a reviewed Research Preview runtime. No Git repository is needed."""

from hashlib import sha256
import io
from pathlib import Path
import secrets
import shlex
import tarfile
from tempfile import TemporaryDirectory

from . import PROTOCOL, driver
from .engine import Trial
from .task import ROOT, canonical

MAIN = """FROM python:3.13-slim
RUN useradd -m -u 10001 agent && mkdir -p /app && chown agent /app
WORKDIR /app
COPY --chmod=755 labdojo /usr/local/bin/labdojo
"""
ENGINE = """FROM python:3.13-slim
WORKDIR /work
COPY runtime.tar runtime.json ./
RUN python -c "import tarfile; tarfile.open('runtime.tar').extractall(filter='data')" && \\
    python -c "import json,hashlib,pathlib; p=pathlib.Path; d=json.loads(p('runtime.json').read_bytes()); assert d=={str(f):hashlib.sha256(f.read_bytes()).hexdigest() for f in p('labdojo').rglob('*') if f.is_file()}"
COPY task/ task/
COPY host.json .
CMD ["python", "-B", "-m", "labdojo.evalkit.server"]
"""
COMPOSE = """services:
  main:
    volumes:
      - channel:/run/labdojo:ro
    depends_on:
      lab:
        condition: service_healthy
  lab:
    build:
      context: ./engine
    network_mode: none
    volumes:
      - channel:/run/labdojo
    healthcheck:
      test: ["CMD", "test", "-S", "/run/labdojo/kit.sock"]
      interval: 1s
      timeout: 3s
      retries: 30
volumes:
  channel:
"""
VERIFIER = """#!/bin/sh
set -eu
umask 077
/usr/local/bin/python3 -I -B - <<'VERIFY'
import json, pathlib, socket
root = pathlib.Path("/logs/verifier")
root.mkdir(parents=True, exist_ok=True)
for name in ("reward.txt", "reward.json", "record.json"):
    (root / name).unlink(missing_ok=True)
with socket.socket(socket.AF_UNIX) as sock:
    sock.settimeout(60)
    sock.connect("/run/labdojo/kit.sock")
    sock.sendall(b'{"op":"verify","token":"__TOKEN__"}\\n')
    record = json.loads(sock.makefile("rb").readline())
if record["identity"].get("profile_sha256") != __PROFILE_SHA256__:
    raise ValueError("unexpected calibration profile in verified trial")
report = record["report"]
reward = {"strict_pass": int(report["strict_pass"]), "score": report["score"]}
(root / "record.json").write_text(json.dumps(record, allow_nan=False))
(root / "reward.json").write_text(json.dumps(reward, allow_nan=False))
VERIFY
"""


def runtime(directory):
    """Pin the exact public file list. Fail closed in a development checkout."""
    from labdojo import REQUIRED_CHECKS
    if "evalkit" not in REQUIRED_CHECKS:
        raise ValueError("export with the installed Research Preview")
    try:
        from labdojo.tests.validate_cli_fingerprint import validate_release
        from labdojo.cli.fingerprint import cli_fingerprint_files
    except ImportError as exc:
        raise ValueError("export with the installed Research Preview") from exc
    files = cli_fingerprint_files()
    base = ROOT.parent
    buffers = {}

    def read(name):
        path = base / name
        if path.resolve() != path or not path.is_relative_to(base) or not path.is_file():
            raise ValueError("invalid runtime path")
        return path.read_bytes()

    for name in files:
        buffers[name] = read(name)
    validate_release(files, buffers.__getitem__)
    if "evalkit/server.py" not in buffers:
        raise ValueError("evaluation runtime missing from the preview")
    hashes = {}
    with tarfile.open(directory / "runtime.tar", "w") as tar:
        for name, data in sorted(buffers.items()):
            entry = tarfile.TarInfo("labdojo/" + name)
            entry.size = len(data)
            tar.addfile(entry, io.BytesIO(data))
            hashes[entry.name] = sha256(data).hexdigest()
    (directory / "runtime.json").write_text(canonical(hashes), encoding="utf-8")


def oracle(trial):
    """Freeze the public example trajectory in the host's solution directory."""
    driver.play(trial)
    lines = ["#!/bin/sh", "set -eu", "labdojo eval task >/dev/null"]
    for row in trial.journal:
        req = row["request"]
        if req["op"] == "finish":
            break
        payload = req["name"] if req["op"] == "stage" else canonical(
            req["action"] if req["op"] == "act" else req["answer"])
        cmd = shlex.join(["labdojo", "eval", req["op"], "--id", req["id"], "--", payload])
        if row["receipt"]["ok"]:
            lines.append(cmd)
        else:
            lines.append("if " + cmd + "; then exit 1; else test $? -eq 2; fi")
    return "\n".join(lines) + "\n"


def export(trial, destination):
    destination = Path(destination).absolute()
    if destination.exists() or destination.is_symlink():
        raise ValueError("destination already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    task, info = trial.task, trial.identity
    token = secrets.token_hex(32)
    options = {k: info[k] for k in ("seed", "lang", "overrides", "model")}
    host = {"options": options, "runtime": info["runtime"], "task": info["task_sha256"], "token": token}
    if "profile" in info:
        options["profile"] = info["profile"]
        host["profile_sha256"] = info["profile_sha256"]
    budget = "\n".join(f"{k} = {v}" for k, v in trial.limits.items())
    config = f"""schema_version = "1.4"
[task]
name = "labdojo/{task.info['id']}"
[environment]
network_mode = "no-network"
[agent]
user = "agent"
timeout_sec = {trial.limits['wall_s']}.0
[metadata]
labdojo_protocol = "{PROTOCOL}"
labdojo_submission = "{task.info['submission']}"
labdojo_model = {canonical(info['model'])}
version = "{task.info['version']}"
language = "{info['lang']}"
[metadata.labdojo_budget]
{budget}
"""
    with TemporaryDirectory(dir=destination.parent) as tmp:
        folder = Path(tmp) / "export"
        folder.mkdir(mode=0o700)
        # The verifier also embeds the credential. Protect every file, at any export path.
        (folder / ".gitignore").write_text("*\n", encoding="utf-8")
        env = folder / "environment"
        engine = env / "engine"
        (engine / "task").mkdir(parents=True, mode=0o700)
        runtime(engine)
        for name, text in task.files.items():
            (engine / "task" / name).write_bytes(text.encode())
        (engine / "host.json").write_text(canonical(host), encoding="utf-8")
        (engine / "Dockerfile").write_text(ENGINE, encoding="utf-8")
        (env / "Dockerfile").write_text(MAIN, encoding="utf-8")
        (env / "docker-compose.yaml").write_text(COMPOSE, encoding="utf-8")
        (env / ".dockerignore").write_text("*\n!Dockerfile\n!labdojo\n", encoding="utf-8")
        (env / "labdojo").write_bytes((ROOT / "client.py").read_bytes())
        (folder / "task.toml").write_text(config, encoding="utf-8")
        guide = ("\n\n使用 'labdojo eval task' 获取公开参数，'labdojo eval act JSON' 执行动作，"
                 "'labdojo eval submit JSON' 交卷，'labdojo eval budget' 查看预算。\n"
                 if info["lang"] == "zh" else
                 "\n\nRun 'labdojo eval task' for public parameters, 'labdojo eval act JSON' to act, "
                 "'labdojo eval submit JSON' to submit and 'labdojo eval budget' to inspect resources.\n")
        (folder / "instruction.md").write_text(task.brief(info["lang"]) + guide, encoding="utf-8")
        (folder / "tests").mkdir()
        verify = folder / "tests" / "test.sh"
        verifier = VERIFIER.replace("__TOKEN__", token).replace("__PROFILE_SHA256__", repr(info.get("profile_sha256")))
        verify.write_text(verifier, encoding="utf-8")
        verify.chmod(0o700)
        has_reference = callable(getattr(task.code, "reference", None))
        if has_reference:
            (folder / "solution").mkdir()
            (folder / "solution").chmod(0o755)
            solve = folder / "solution" / "solve.sh"
            solve.write_text(oracle(Trial(task, mode="harbor", **options)), encoding="utf-8")
            solve.chmod(0o755)
        folder.rename(destination)
    return {"folder": str(destination), "oracle": has_reference, "task_sha256": info["task_sha256"],
            **trial.profile_info()}
