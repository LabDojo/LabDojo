"""Independent, deterministic source identity for the Research Preview CLI.

There is no mapping to an official benchmark version. A modified installation
gets its own identity. Private inputs in a custom scenario are excluded from
the identity attached to public receipts.
"""

from functools import cache
import hashlib
import json
from pathlib import Path
import tomllib

from labdojo.paths import ROOT, WORKCELLS


def _public_payload(path):
    """带 [hidden] 的 TOML 去掉顶层 hidden 后输出规范化 JSON；其余文件返回原始字节。"""
    raw = path.read_bytes()
    if path.suffix != ".toml":
        return raw
    data = tomllib.loads(raw.decode("utf-8"))
    if "hidden" not in data:
        return raw
    public_view = {key: value for key, value in data.items() if key != "hidden"}
    return json.dumps(
        public_view, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _fingerprint(files, *, public_only=False):
    """按相对路径排序，逐笔更新路径和内容摘要。接受相对路径或绝对路径。"""
    digest = hashlib.sha256()
    for name in sorted(files):
        path = Path(name)
        if not path.is_absolute():
            path = ROOT / name
        payload = _public_payload(path) if public_only else path.read_bytes()
        digest.update(str(name).encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(payload).digest())
    return digest.hexdigest()


def fingerprint_files(files, *, public_only=False):
    """公开入口：按相对路径排序计算给定文件集合的 SHA-256 指纹。"""
    return _fingerprint(files, public_only=public_only)


def cli_fingerprint_files():
    """Include all runtime Python and simulation settings, including new adapters."""
    paths = [*ROOT.glob("*.py"), *ROOT.glob("*.toml")]
    for folder in ("cli", "simulator", "tools", "interfaces", "examples", "visibility_contract", "specs",
                   "calibration", "labworld"):
        paths.extend(p for p in (ROOT / folder).rglob("*") if p.suffix in {".py", ".toml", ".json"})
    # Freeze the runner with the CLI. Individual tasks carry their own content digest.
    paths.extend((ROOT / "evalkit").glob("*.py"))
    paths.extend(p for p in (ROOT / "evalkit/world").glob("*") if p.suffix in {".py", ".toml"})
    # A Harbor engine needs the same transfer fault rules as the local runner.
    paths.extend(ROOT / "validate" / name for name in ("__init__.py", "contract.py", "faults.py"))
    for folder in ("train", "train/adapters"):
        paths.extend((ROOT / folder).glob("*.py"))
    paths.extend(WORKCELLS.glob("*/*.toml"))
    paths.extend(WORKCELLS.glob("*/l5_hall_mother_layout.json"))
    return sorted(path.relative_to(ROOT).as_posix() for path in paths if path.is_file())


@cache
def cli_evaluation_version():
    return _fingerprint(cli_fingerprint_files())


@cache
def cli_public_evaluation_version():
    return _fingerprint(cli_fingerprint_files(), public_only=True)


# Public installations freeze one complete runtime, including all LabWorld assets.
def material_fingerprint_files():
    return cli_fingerprint_files()


def material_evaluation_version(*, public_only=False):
    return cli_public_evaluation_version() if public_only else cli_evaluation_version()
