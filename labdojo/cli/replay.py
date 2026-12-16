"""按评估方 CLI JSONL 重新执行会话。仅宿主可调用。

    python3 -B -m labdojo.cli.replay evaluator.jsonl [--scenario PATH]
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import tomllib

from labdojo.paths import ROOT

from .core import Core
from .fingerprint import cli_evaluation_version
from .log import validate_record
from .receipt import canonical_json
from .session import Session
from .unified_world import (
    LEGACY_WORLD_BACKEND,
    UNIFIED_WORLD_BACKEND,
    UNIFIED_WORLD_SCHEMA_VERSION,
    UnifiedWorldConfigError,
    resolve_world_backend,
)


_WALL_CLOCK_FIELDS = frozenset(("opened_at", "sealed_at", "closed_at", "error_stack"))
_UNIFIED_ONLY_MANIFEST_KEYS = frozenset((
    "unified_world_schema_version",
    "world_backend_source",
    "public_scenario_sha256",
    "scenario_toml",
    "layout_toml",
    "layout_ref",
))


class ReplayError(ValueError):
    """The recorded session cannot be reproduced by the current implementation."""


def _read_rows(text):
    rows = []
    # JSON can contain literal Unicode line separators inside quoted strings.
    for seq, line in enumerate(text.rstrip("\n").split("\n"), 1):
        try:
            record = json.loads(line)
            if not isinstance(record, dict) or not isinstance(record.get("record_type"), str):
                raise ValueError("Invalid record type")
            validate_record(record)
            canonical_json(record).encode("utf-8")
        except (ValueError, RecursionError) as exc:
            raise ReplayError(f"Invalid action log record on line {seq}") from exc
        if record["seq"] != seq:
            raise ReplayError(f"Action log sequence mismatch on line {seq}")
        rows.append(record)
    if rows[0]["record_type"] != "session_open":
        raise ReplayError("Action log must begin with session_open")
    return rows


def _input_manifest(rows):
    manifests = []
    for record in rows:
        field = {"receipt": "hidden_state", "session_close": "final_state"}.get(record["record_type"])
        if field is not None and "input_manifest" in record.get(field, {}):
            manifests.append(record[field]["input_manifest"])
    if len(manifests) != 1 or not isinstance(manifests[0], dict):
        raise ReplayError("Expected one evaluator input manifest")
    return manifests[0]


def _decode_token(value):
    if value is None or type(value) in (str, bool, int):
        return value
    if isinstance(value, dict) and value.keys() == {"utf8_surrogate_hex"}:
        return bytes.fromhex(value["utf8_surrogate_hex"]).decode("utf-8", "surrogatepass")
    raise ValueError("Invalid recorded argument token")


def _requests(rows):
    requests = {}
    for record in rows:
        if record["record_type"] != "request":
            continue
        seq = record["seq"]
        metadata = record.get("arguments", {}).get("_cli_request")
        if not isinstance(metadata, dict) or type(metadata.get("batch_child")) is not bool:
            raise ReplayError(f"Missing request metadata at seq {seq}")
        if metadata["batch_child"]:
            continue
        caller = metadata.get("caller")
        argv = metadata.get("argv")
        if not isinstance(caller, str) or not caller or (argv is not None and not isinstance(argv, list)):
            raise ReplayError(f"Invalid recorded invocation at seq {seq}")
        try:
            tokens = None if argv is None else [_decode_token(token) for token in argv]
        except (TypeError, ValueError) as exc:
            raise ReplayError(f"Invalid recorded argv at seq {seq}") from exc
        requests[seq] = record, tokens, caller
    return requests


def _compare_rows(expected, actual):
    if len(expected) != len(actual):
        raise ReplayError(f"Action log length mismatch: {len(expected)} vs {len(actual)}")
    for left, right in zip(expected, actual, strict=True):
        def normalized(row):
            return canonical_json({k: v for k, v in row.items() if k not in _WALL_CLOCK_FIELDS})
        reference, replayed = normalized(left), normalized(right)
        if reference != replayed:
            offset = _first_difference(reference, replayed)
            raise ReplayError(f"Action log mismatch at seq {left['seq']} ({left['record_type']}), byte offset {offset}")


def _first_difference(left, right):
    left_bytes, right_bytes = left.encode("utf-8"), right.encode("utf-8")
    return next((index for index, (a, b) in enumerate(zip(left_bytes, right_bytes)) if a != b),
                min(len(left_bytes), len(right_bytes)))


def _canonical_json_sha256(value):
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ReplayError("Configuration is not JSON-serializable") from exc
    return sha256(encoded.encode("utf-8")).hexdigest()


def _resolve_unified_layout_path(scenario_path: Path | None, layout_ref: str) -> Path:
    cand = Path(layout_ref)
    if cand.is_absolute():
        return cand
    root_cand = ROOT / cand
    if root_cand.is_file() or scenario_path is None:
        return root_cand
    return scenario_path.parent / cand


def _detect_replay_backend(rows, manifest):
    """Fail-closed backend classification from input_manifest and every evaluator record."""
    has_backend = "world_backend" in manifest
    raw_backend = manifest.get("world_backend")
    if has_backend and (type(raw_backend) is not str or raw_backend not in (LEGACY_WORLD_BACKEND, UNIFIED_WORLD_BACKEND)):
        raise ReplayError(f"Unsupported or unverifiable world_backend in input manifest: {raw_backend!r}")

    if raw_backend == UNIFIED_WORLD_BACKEND:
        schema_ver = manifest.get("unified_world_schema_version")
        if type(schema_ver) is not int or schema_ver != UNIFIED_WORLD_SCHEMA_VERSION:
            raise ReplayError(
                f"Unsupported unified_world_schema_version in input manifest: {schema_ver!r} "
                f"(expected {UNIFIED_WORLD_SCHEMA_VERSION})"
            )
        if manifest.get("world_backend_source") != "public":
            raise ReplayError("Unverifiable world_backend_source in unified input manifest")
        if manifest.get("fingerprint_algorithm") != "sha256-path-nul-file-sha256":
            raise ReplayError("Unsupported fingerprint_algorithm in unified input manifest")
        if "evaluation_version" in manifest and manifest["evaluation_version"] != rows[0]["source"]["evaluation_version"]:
            raise ReplayError("Unified input manifest evaluation_version mismatch")
        for record in rows:
            kind = record["record_type"]
            field = {"receipt": "hidden_state", "session_close": "final_state"}.get(kind)
            if field is None:
                continue
            state = record.get(field)
            if not isinstance(state, dict):
                raise ReplayError(f"Missing {field} object at seq {record['seq']}")
            if state.get("world_backend") != UNIFIED_WORLD_BACKEND:
                raise ReplayError(f"Record world_backend mismatch at seq {record['seq']} ({kind})")
            rec_ver = state.get("unified_world_schema_version")
            if type(rec_ver) is not int or rec_ver != UNIFIED_WORLD_SCHEMA_VERSION:
                raise ReplayError(f"Record unified_world_schema_version mismatch at seq {record['seq']} ({kind})")
        return UNIFIED_WORLD_BACKEND

    if _UNIFIED_ONLY_MANIFEST_KEYS.intersection(manifest):
        raise ReplayError("Unverifiable backend: unified manifest fields present without world_backend='unified'")
    for record in rows:
        kind = record["record_type"]
        field = {"receipt": "hidden_state", "session_close": "final_state"}.get(kind)
        if field is None:
            continue
        state = record.get(field)
        if not isinstance(state, dict):
            continue
        if "unified_world_schema_version" in state:
            raise ReplayError(f"Unverifiable unified_world_schema_version marker on non-unified log at seq {record['seq']}")
        rec_backend = state.get("world_backend")
        if rec_backend is not None and rec_backend != LEGACY_WORLD_BACKEND:
            raise ReplayError(f"Inconsistent or unverifiable world_backend marker at seq {record['seq']}: {rec_backend!r}")
    return LEGACY_WORLD_BACKEND


def _require_hex_digest(manifest, key):
    val = manifest.get(key)
    if type(val) is not str or len(val) != 64:
        raise ReplayError(f"Missing or malformed {key} in unified input manifest")
    try:
        bytes.fromhex(val)
    except ValueError as exc:
        raise ReplayError(f"Malformed hex digest for {key} in unified input manifest") from exc
    return val


def _build_unified_replay_session(opened, source, manifest, *, scenario: Path | str | None = None):
    """Reconstruct a unified Session from explicit --scenario or recorded raw TOML/JSON manifest."""
    expected_scenario_sha = _require_hex_digest(manifest, "scenario_sha256")
    expected_public_sha = _require_hex_digest(manifest, "public_scenario_sha256")
    expected_layout_sha = _require_hex_digest(manifest, "layout_sha256")
    recorded_layout_ref = manifest.get("layout_ref")
    if type(recorded_layout_ref) is not str or not recorded_layout_ref.strip():
        raise ReplayError("Missing recorded layout_ref in unified input manifest")

    if scenario is not None:
        if "scenario_toml" in manifest:
            rec_sc_toml = manifest["scenario_toml"]
            if type(rec_sc_toml) is not str or sha256(rec_sc_toml.encode("utf-8")).hexdigest() != expected_scenario_sha:
                raise ReplayError("CLI input manifest mismatch: recorded scenario_toml digest")
        if "layout_toml" in manifest:
            rec_lay_toml = manifest["layout_toml"]
            if type(rec_lay_toml) is not str or sha256(rec_lay_toml.encode("utf-8")).hexdigest() != expected_layout_sha:
                raise ReplayError("CLI input manifest mismatch: recorded layout_toml digest")
        if "scenario_json" in manifest:
            rec_sc_json = manifest["scenario_json"]
            if type(rec_sc_json) is not str or sha256(rec_sc_json.encode("utf-8")).hexdigest() != expected_scenario_sha:
                raise ReplayError("CLI input manifest mismatch: recorded scenario_json digest")
        sc_path = Path(scenario)
        if not sc_path.is_file():
            raise ReplayError(f"Scenario file not found: {sc_path}")
        try:
            backend_res = resolve_world_backend(sc_path)
        except UnifiedWorldConfigError as exc:
            raise ReplayError(f"Invalid --scenario backend declaration: {exc}") from exc
        if backend_res.backend != UNIFIED_WORLD_BACKEND:
            raise ReplayError(
                f"Backend mismatch: recorded log is {UNIFIED_WORLD_BACKEND!r}, "
                f"but --scenario resolves to {backend_res.backend!r}"
            )
        raw_bytes = sc_path.read_bytes()
        if sha256(raw_bytes).hexdigest() != expected_scenario_sha:
            raise ReplayError("CLI input manifest mismatch: scenario digest")
        try:
            parsed = tomllib.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            raise ReplayError("Could not parse --scenario TOML") from exc
        if not isinstance(parsed.get("public"), dict):
            raise ReplayError("Missing [public] table in --scenario")
        if _canonical_json_sha256(parsed["public"]) != expected_public_sha:
            raise ReplayError("CLI input manifest mismatch: public scenario digest")
        layout_ref = parsed["public"].get("layout")
        if layout_ref != recorded_layout_ref:
            raise ReplayError("CLI input manifest mismatch: layout_ref")
        layout_path = _resolve_unified_layout_path(sc_path, layout_ref)
        if not layout_path.is_file():
            raise ReplayError(f"Missing external layout dependency {layout_ref!r} (expected at {layout_path})")
        if sha256(layout_path.read_bytes()).hexdigest() != expected_layout_sha:
            raise ReplayError("CLI input manifest mismatch: layout digest")
        try:
            return Session(sc_path, session_id=opened["session_id"], source_commit=source["source_commit"])
        except (UnifiedWorldConfigError, KeyError, OSError, TypeError, ValueError) as exc:
            raise ReplayError(f"Could not load unified session from --scenario: {exc}") from exc

    scenario_toml = manifest.get("scenario_toml")
    scenario_json = manifest.get("scenario_json")
    if scenario_toml is None and scenario_json is None:
        raise ReplayError("Missing recorded scenario_toml in unified input manifest; supply --scenario to replay")

    if scenario_toml is not None:
        if type(scenario_toml) is not str or not scenario_toml.strip():
            raise ReplayError("Invalid recorded scenario_toml in unified input manifest")
        scenario_bytes = scenario_toml.encode("utf-8")
        if sha256(scenario_bytes).hexdigest() != expected_scenario_sha:
            raise ReplayError("CLI input manifest mismatch: scenario digest")
        try:
            parsed = tomllib.loads(scenario_toml)
        except tomllib.TOMLDecodeError as exc:
            raise ReplayError("Could not parse recorded scenario_toml") from exc
        if not isinstance(parsed.get("public"), dict):
            raise ReplayError("Missing [public] table in recorded scenario_toml")
        if parsed["public"].get("world") != UNIFIED_WORLD_BACKEND:
            raise ReplayError("Backend mismatch: recorded scenario_toml does not declare [public].world = 'unified'")
        if _canonical_json_sha256(parsed["public"]) != expected_public_sha:
            raise ReplayError("CLI input manifest mismatch: public scenario digest")
        if parsed["public"].get("layout") != recorded_layout_ref:
            raise ReplayError("CLI input manifest mismatch: layout_ref")

        layout_toml = manifest.get("layout_toml")
        layout_bytes = None
        if layout_toml is not None:
            if type(layout_toml) is not str or not layout_toml.strip():
                raise ReplayError("Invalid recorded layout_toml in unified input manifest")
            layout_bytes = layout_toml.encode("utf-8")
            if sha256(layout_bytes).hexdigest() != expected_layout_sha:
                raise ReplayError("CLI input manifest mismatch: layout digest")

        cand = Path(recorded_layout_ref)
        with tempfile.TemporaryDirectory(prefix="labdojo-unified-replay-") as tmp:
            tmp_root = Path(tmp).resolve()
            staged_sc = tmp_root / "__replay_scenario__.toml"
            staged_sc.write_bytes(scenario_bytes)
            if cand.is_absolute():
                if not cand.is_file():
                    raise ReplayError(
                        f"Missing external layout dependency {recorded_layout_ref!r}; restore layout file or supply --scenario"
                    )
                if sha256(cand.read_bytes()).hexdigest() != expected_layout_sha:
                    raise ReplayError("CLI input manifest mismatch: layout digest")
            elif (ROOT / cand).is_file():
                if sha256((ROOT / cand).read_bytes()).hexdigest() != expected_layout_sha:
                    raise ReplayError("CLI input manifest mismatch: layout digest")
            else:
                if layout_bytes is None:
                    raise ReplayError(
                        f"Missing external layout dependency {recorded_layout_ref!r}: "
                        "layout_toml not recorded and not found under repo root; supply --scenario"
                    )
                staged_layout = (tmp_root / cand).resolve()
                if tmp_root not in staged_layout.parents or staged_layout == staged_sc:
                    raise ReplayError(
                        f"External layout reference {recorded_layout_ref!r} escapes staging root; supply --scenario"
                    )
                staged_layout.parent.mkdir(parents=True, exist_ok=True)
                staged_layout.write_bytes(layout_bytes)
            try:
                return Session(staged_sc, session_id=opened["session_id"], source_commit=source["source_commit"])
            except (UnifiedWorldConfigError, KeyError, OSError, TypeError, ValueError) as exc:
                raise ReplayError(f"Could not rebuild recorded unified session: {exc}") from exc

    if type(scenario_json) is not str:
        raise ReplayError("Invalid recorded scenario_json in unified input manifest")
    if sha256(scenario_json.encode("utf-8")).hexdigest() != expected_scenario_sha:
        raise ReplayError("CLI input manifest mismatch: scenario digest")
    try:
        recorded_dict = json.loads(scenario_json)
    except ValueError as exc:
        raise ReplayError("Could not parse recorded scenario_json") from exc
    if not isinstance(recorded_dict, dict) or not isinstance(recorded_dict.get("public"), dict):
        raise ReplayError("Expected a recorded scenario object with [public]")
    if _canonical_json_sha256(recorded_dict["public"]) != expected_public_sha:
        raise ReplayError("CLI input manifest mismatch: public scenario digest")
    layout_path = _resolve_unified_layout_path(None, recorded_layout_ref)
    if not layout_path.is_file():
        raise ReplayError(f"Missing external layout dependency {recorded_layout_ref!r}; supply --scenario")
    if sha256(layout_path.read_bytes()).hexdigest() != expected_layout_sha:
        raise ReplayError("CLI input manifest mismatch: layout digest")
    try:
        return Session(recorded_dict, session_id=opened["session_id"], source_commit=source["source_commit"])
    except (UnifiedWorldConfigError, KeyError, OSError, TypeError, ValueError) as exc:
        raise ReplayError(f"Could not rebuild recorded unified mapping session: {exc}") from exc


def replay_jsonl(text: str, *, scenario: Path | str | dict | None = None) -> Session:
    """Rebuild one session. Legacy callers can supply the scenario as a dictionary."""
    rows = _read_rows(text)
    opened = rows[0]
    source = opened["source"]
    if source["surface"] != "cli_v1" or source["evaluation_version"] != cli_evaluation_version():
        raise ReplayError(
            f"CLI evaluation fingerprint mismatch. Replay with the recorded source commit {source['source_commit']}."
        )
    manifest = _input_manifest(rows)
    backend = _detect_replay_backend(rows, manifest)
    if backend == UNIFIED_WORLD_BACKEND:
        if isinstance(scenario, dict):
            raise ReplayError("Explicit scenario for unified replay must be a TOML file path")
        session = _build_unified_replay_session(opened, source, manifest, scenario=scenario)
        current_manifest = session.log.input_manifest()
        if canonical_json(manifest) != canonical_json(current_manifest):
            raise ReplayError("CLI input manifest mismatch")
    else:
        scenario_json = manifest.get("scenario_json")
        if not isinstance(scenario_json, str):
            raise ReplayError("Missing recorded scenario configuration")
        if sha256(scenario_json.encode("utf-8")).hexdigest() != manifest.get("scenario_sha256"):
            raise ReplayError("CLI input manifest mismatch: scenario digest")
        try:
            recorded_scenario = json.loads(scenario_json)
            if not isinstance(recorded_scenario, dict):
                raise ValueError("Expected a recorded scenario object")
            rec_backend = resolve_world_backend(recorded_scenario).backend
        except (UnifiedWorldConfigError, KeyError, TypeError, ValueError) as exc:
            raise ReplayError("Unverifiable recorded scenario configuration") from exc
        if rec_backend != LEGACY_WORLD_BACKEND:
            raise ReplayError(
                f"Backend mismatch: recorded log implies {LEGACY_WORLD_BACKEND!r}, "
                f"but recorded scenario declares {rec_backend!r}"
            )
        if scenario is not None:
            try:
                source_scenario = scenario if isinstance(scenario, dict) else Path(scenario)
                sc_backend = resolve_world_backend(source_scenario).backend
            except UnifiedWorldConfigError as exc:
                raise ReplayError(f"Invalid --scenario backend declaration: {exc}") from exc
            if sc_backend != LEGACY_WORLD_BACKEND:
                raise ReplayError(
                    f"Backend mismatch: recorded log is {LEGACY_WORLD_BACKEND!r}, "
                    f"but --scenario resolves to {sc_backend!r}"
                )
        try:
            session = Session(recorded_scenario if scenario is None else scenario,
                              session_id=opened["session_id"], source_commit=source["source_commit"])
        except (UnifiedWorldConfigError, KeyError, OSError, TypeError, ValueError) as exc:
            raise ReplayError("Could not load recorded session inputs") from exc
        current_manifest = session.log.input_manifest()
        if canonical_json(manifest) != canonical_json(current_manifest):
            raise ReplayError("CLI input manifest mismatch")

    pending = _requests(rows)
    session.log.expect_arrivals({seq: request["time_s"] for seq, (request, _, _) in pending.items()})
    session.open_log(source["interface"])
    # Outer receipt order reflects execution order even when more requests
    # arrived during a batch. Batch children are executed by their outer request.
    for record in rows:
        kind = record["record_type"]
        if kind == "inert_depth_draw_v1":
            raise ReplayError("This log requires an extension outside the research preview")
        if kind == "session_close" and record["reason"] != "submitted":
            session.close(reason=record["reason"], interface=record["source"]["interface"])
        if kind != "receipt" or record["request_seq"] not in pending:
            continue
        seq = record["request_seq"]
        request, argv, caller = pending.pop(seq)
        evidence = record.get("hidden_state", {})
        publish = None
        if evidence.get("transport_delivery_unconfirmed") is True:
            publish = lambda _receipt: None
        elif evidence.get("transport_delivered") is False:
            publish = lambda _receipt: False
        reply = Core.execute(session, argv, interface=request["source"]["interface"], caller=caller,
                             received_seq=seq, publish=publish)
        expected = canonical_json(evidence.get("public_receipt"))
        diagnostic = f"Public receipt mismatch at seq {record['seq']} (request seq {seq})"
        if reply.exit_code != record.get("exit_code"):
            raise ReplayError(f"{diagnostic}, field exit_code")
        actual = reply.to_json()
        if actual != expected:
            raise ReplayError(f"{diagnostic}, byte offset {_first_difference(expected, actual)}")
    if pending:
        raise ReplayError(f"Missing receipt for request seq {min(pending)}")
    _compare_rows(rows, _read_rows(session.evaluator_jsonl()))
    if backend == UNIFIED_WORLD_BACKEND:
        if session.world_backend != UNIFIED_WORLD_BACKEND or session.unified_world_schema_version != UNIFIED_WORLD_SCHEMA_VERSION:
            raise ReplayError("Replayed unified session backend/schema invariant failed")
        session.world.check_invariants()
        session.unified_session.slot_index.check_invariants()
    return session


def main(argv=None):
    parser = argparse.ArgumentParser(description="Replay a CLI evaluator action log")
    parser.add_argument("log", type=Path, help="evaluator JSONL file")
    parser.add_argument("--scenario", type=Path, help="verify against the original scenario configuration")
    args = parser.parse_args(argv)
    try:
        replay_jsonl(args.log.read_bytes().decode("utf-8"), scenario=args.scenario)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"CLI replay failed: {exc}\n")
    print("CLI replay checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
