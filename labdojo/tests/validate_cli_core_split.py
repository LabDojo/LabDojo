"""Test CLI imports, instance snapshots and dispatch in the preview scenarios."""

from __future__ import annotations

from contextlib import closing
import importlib
import subprocess
import sys
from unittest.mock import patch

from labdojo.cli import core, fingerprint, instance_describe, instance_tables, request_parse, units
from labdojo.cli.core import Core
from labdojo.cli.errors import UnsupportedAction
from labdojo.cli.receipt import canonical_json
from labdojo.cli.session import Session
from labdojo.paths import ROOT
from labdojo.simulator.device_commands import ValidationError


# 拆包前 labdojo.cli.core 全部非 dunder 模块级符号全集（147 项，确保零丢失）
_EXPECTED_CORE_SYMBOLS = frozenset((
    "Callable", "Core", "DEFINED_ERRORS", "DEVICE_ERRORS", "DefinedExecutionError",
    "EXIT_INTERNAL_ERROR", "EXIT_OK", "FrameworkError", "Job", "Literal",
    "MAX_TIME_US", "Mapping", "Receipt", "Request", "SessionSealed",
    "StationAction", "UnsupportedAction", "ValidationError",
    "_ACTION_OPTIONS", "_BATCH_CHARGED", "_COMMANDS", "_ERROR_HELP", "_Envelope",
    "_GENERIC_FAULTS", "_GENERIC_RETURNS",
    "_INSTANCE_ANALYTICAL_POSITIONS", "_INSTANCE_ARM_STATE_TYPES",
    "_INSTANCE_BATCH_COMMANDS", "_INSTANCE_BATCH_OPT_IN_ASSETS",
    "_INSTANCE_BATCH_R_COMMANDS", "_INSTANCE_BIACORE_FLOW_CELLS",
    "_INSTANCE_CULTURE_NUMBER_FIELDS", "_INSTANCE_DNA_ACCESS",
    "_INSTANCE_DNA_COMMANDS", "_INSTANCE_FIXED_ARMS", "_INSTANCE_HOTEL_SLOTS",
    "_INSTANCE_LIQUID_HANDLER_COMMANDS", "_INSTANCE_LIQUID_HANDLER_STAGED_COMMANDS",
    "_INSTANCE_LOADED_POSITIONS", "_INSTANCE_MAGLEV_PLATFORMS",
    "_INSTANCE_MULTICHANNEL_CHANNELS", "_INSTANCE_MULTICHANNEL_MULTI_PLATE_COPY",
    "_INSTANCE_NUCLEIC_SETTINGS", "_INSTANCE_OPTICAL_COMMANDS",
    "_INSTANCE_OPTICAL_SETTINGS", "_INSTANCE_PLATE_STATE_TYPES",
    "_INSTANCE_STATE_FIELDS", "_INSTANCE_STATE_TYPES", "_INSTANCE_STOREX_ASSETS",
    "_INSTANCE_STOREX_SLOTS", "_INSTANCE_TRANSPORT_ARMS",
    "_INSTANCE_TRAY_POSITIONS", "_INSTANCE_TRAY_STATE_TYPES",
    "_INSTANCE_WEIGHING_ACTIONS", "_INSTANCE_WEIGHING_COMMANDS",
    "_INSTANCE_WELL_RE",
    "_LABWARE_LIST_USAGE", "_LOG_FIELDS", "_MUTATIONS", "_READ_FIELDS",
    "_RequestRecord", "_argument_specs", "_batch_commands", "_batch_lines",
    "_budget_delta", "_cached_batch_requests", "_cancel_release_job",
    "_check_names", "_count", "_declares_labware", "_describe",
    "_describe_instance", "_device_identifier", "_digest", "_dispatch",
    "_dry_run", "_envelope", "_execute_batch", "_failed_absorbance_read",
    "_failure_state", "_finish_request", "_flag_values", "_instance_count",
    "_instance_enum", "_instance_guide", "_instance_nonnegative_number",
    "_invalid", "_is_batch_exempt_query", "_job_receipt", "_json",
    "_json_object", "_log_batch", "_log_receipt", "_log_request",
    "_normalize", "_normalize_device", "_number", "_parameter",
    "_parameter_echo", "_pending_transfer_check", "_positive_time",
    "_project_dna_status", "_project_fragment_status",
    "_project_liquid_handler_mix", "_project_liquid_handler_status",
    "_project_mermade_status", "_project_mover_entry",
    "_project_multichannel_manual", "_project_multichannel_status",
    "_project_nucleic_manual", "_project_pending_dispense",
    "_project_planar_topology", "_project_qubit_status",
    "_project_seqstudio_plan", "_project_seqstudio_status",
    "_project_storex_status", "_project_synthetic_assay_status",
    "_project_weighing_status",
    "_public_batch_parameters", "_public_parameters", "_publish_reply", "_read",
    "_reject_pending_transfer_conflict", "_replay", "_replay_token",
    "_reply_evidence", "_request", "_usage", "_values", "_wait",
    "canonical_json", "check_value", "clock_difference", "dataclass", "devices",
    "error_payload", "format_exc", "isfinite", "json", "log_budget",
    "parse_quantity", "re", "replace", "sha256", "shlex", "utc_timestamp",
    "visibility",
))


def _require(cond: bool, message: str) -> None:
    if not cond:
        raise AssertionError(message)


def check_cold_imports_and_no_cycle() -> None:
    """6 个独立子进程冷导入全部退出 0，且冷导入子模块不触发循环导入。"""
    targets = (
        (
            "labdojo.cli.core",
            "assert 'labdojo.cli.instance_describe' in sys.modules "
            "and 'labdojo.cli.instance_tables' in sys.modules "
            "and 'labdojo.cli.request_parse' in sys.modules",
        ),
        (
            "labdojo.cli.instance_tables",
            "assert 'labdojo.cli.core' not in sys.modules "
            "and 'labdojo.cli.instance_describe' not in sys.modules "
            "and 'labdojo.cli.session' not in sys.modules",
        ),
        ("labdojo.cli.instance_describe", "assert 'labdojo.cli.core' not in sys.modules"),
        ("labdojo.cli.request_parse", "assert 'labdojo.cli.core' not in sys.modules"),
        ("labdojo.cli.session", "assert 'labdojo.cli.core' not in sys.modules"),
        ("labdojo.cli.visibility", "assert 'labdojo.cli.core' not in sys.modules"),
    )
    for mod_name, assertion in targets:
        code = f"import importlib, sys; importlib.import_module({mod_name!r}); {assertion}"
        proc = subprocess.run(
            [sys.executable, "-B", "-c", code],
            cwd=str(ROOT.parent),
            capture_output=True,
            text=True,
            timeout=20.0,
            check=False,
        )
        _require(
            proc.returncode == 0,
            f"Cold import failed for {mod_name} (rc={proc.returncode}): {proc.stdout} {proc.stderr}",
        )


def check_symbol_reexports_and_fingerprint() -> None:
    """核对 core/instance_describe 全量符号再导出、全 cli/*.py < 1000 行门禁、fingerprint 收录与零漂移。"""
    actual_core_dir = set(dir(core))
    missing = sorted(_EXPECTED_CORE_SYMBOLS - actual_core_dir)
    _require(not missing, f"core missing re-exported symbols: {missing}")

    exported_inst = instance_describe._EXPORTED_SYMBOLS
    _require(len(exported_inst) == 53, f"Expected 53 instance_describe symbols, got {len(exported_inst)}")
    for sym in exported_inst:
        _require(hasattr(core, sym), f"core missing exported symbol {sym}")
        _require(
            getattr(core, sym) is getattr(instance_describe, sym),
            f"core.{sym} identity differs from instance_describe.{sym}",
        )

    table_syms = instance_tables._TABLE_SYMBOLS
    _require(len(table_syms) == 31, f"Expected 31 instance_tables symbols, got {len(table_syms)}")
    for sym in table_syms:
        _require(hasattr(instance_describe, sym) and hasattr(core, sym), f"Missing table symbol {sym}")
        _require(
            getattr(core, sym) is getattr(instance_describe, sym) is getattr(instance_tables, sym),
            f"Identity mismatch for table symbol {sym}",
        )

    exported_parse = request_parse._EXPORTED_SYMBOLS
    _require(len(exported_parse) == 32, f"Expected 32 request_parse symbols, got {len(exported_parse)}")
    for sym in exported_parse:
        _require(hasattr(core, sym), f"core missing exported symbol {sym}")
        _require(
            getattr(core, sym) is getattr(request_parse, sym),
            f"core.{sym} identity differs from request_parse.{sym}",
        )

    inst_lines = len((ROOT / "cli" / "instance_describe.py").read_text(encoding="utf-8").splitlines())
    _require(inst_lines < 750, f"instance_describe.py must be under 750 lines, got {inst_lines} lines")

    # 架构门禁：labdojo/cli/*.py 100% 严格小于 1000 行
    oversized = []
    for py_file in sorted((ROOT / "cli").glob("*.py")):
        nlines = len(py_file.read_text(encoding="utf-8").splitlines())
        if nlines >= 1000:
            oversized.append((py_file.name, nlines))
    _require(not oversized, f"cli/*.py files >= 1000 lines: {oversized}")

    fp_files = fingerprint.cli_fingerprint_files()
    _require("cli/instance_describe.py" in fp_files, "cli/instance_describe.py missing from cli_fingerprint_files()")
    _require("cli/instance_tables.py" in fp_files, "cli/instance_tables.py missing from cli_fingerprint_files()")
    _require("cli/request_parse.py" in fp_files, "cli/request_parse.py missing from cli_fingerprint_files()")
    # The independent release digest is verified by validate_cli_fingerprint.
    _require(fingerprint.cli_evaluation_version() == fingerprint.fingerprint_files(fp_files),
             "The live version does not identify all preview files")


def check_multi_device_describe_instance_snapshots() -> None:
    """多形态真实场景 describe --instance 回归与双入口逐字节一致。"""
    cases = (
        ("preview.toml", "flex", "liquid_handler", {"read", "set", "transfer"}),
        ("preview.toml", "reader", "absorbance_reader", {"read", "read_absorbance"}),
        ("preview_8ch.toml", "flex", "liquid_handler_8ch", {"read", "transfer"}),
        ("preview_96.toml", "flex", "liquid_handler_96", {"read", "transfer"}),
    )
    for scenario_name, device, expected_asset, required_cmds in cases:
        scenario_path = ROOT / "examples" / scenario_name
        with closing(Session(scenario_path)) as session:
            reply = Core.execute(session, ["describe", device, "--instance"], interface="cli")
            _require(reply.ok, f"{scenario_name}/{device}: describe --instance failed: {reply.to_dict()}")
            result = reply.to_dict()["result"]
            _require(result["device"] == device and result["asset"] == expected_asset,
                     f"{scenario_name}/{device}: unexpected header {result.get('device')}/{result.get('asset')}")
            _require(required_cmds <= set(result["commands"]),
                     f"{scenario_name}/{device}: missing commands {required_cmds - set(result['commands'])}")
            _require(isinstance(result["status"]["public_state"], dict),
                     f"{scenario_name}/{device}: missing status.public_state")

            direct_core = core._describe_instance(session, device)
            direct_sub = instance_describe._describe_instance(session, device)
            _require(
                canonical_json(direct_core) == canonical_json(direct_sub) == canonical_json(result),
                f"{scenario_name}/{device}: core vs instance_describe vs Core.execute snapshot mismatch",
            )


def check_core_monkeypatch_facade() -> None:
    """对 core.<symbol> 打 monkeypatch 均通过薄门面动态生效，且绝不污染 instance_describe 全局。"""
    orig_proj = instance_describe._project_liquid_handler_status
    orig_optical = instance_describe._INSTANCE_OPTICAL_COMMANDS
    orig_describe = core._describe

    scenario_path = ROOT / "examples" / "preview.toml"
    with closing(Session(scenario_path)) as session:
        # 1) monkeypatch core._project_liquid_handler_status
        seen_calls = []

        def fake_proj(sess, dev, status, mix_spec, volume_spec, *, staged):
            seen_calls.append((dev, staged))
            out = orig_proj(sess, dev, status, mix_spec, volume_spec, staged=staged)
            return out | {"state": "patched_facade_ok"}

        with patch.object(core, "_project_liquid_handler_status", fake_proj):
            reply = Core.execute(session, ["describe", "flex", "--instance"], interface="cli")
            _require(reply.ok, f"Patched flex describe failed: {reply.to_dict()}")
            _require(reply.to_dict()["result"]["status"]["state"] == "patched_facade_ok",
                     "Monkeypatch on core._project_liquid_handler_status did not take effect")
            _require(seen_calls == [("flex", False)], f"Unexpected patched call log: {seen_calls}")
            _require(
                instance_describe._project_liquid_handler_status is orig_proj,
                "Patching core mutated instance_describe._project_liquid_handler_status",
            )

        # 2) monkeypatch core / instance_describe / instance_tables._INSTANCE_OPTICAL_COMMANDS 常量表
        for target_mod, label in (
            (core, "core"),
            (instance_describe, "instance_describe"),
            (instance_tables, "instance_tables"),
        ):
            with patch.object(target_mod, "_INSTANCE_OPTICAL_COMMANDS", ("read", "set")):
                reply = Core.execute(session, ["describe", "reader", "--instance"], interface="cli")
                _require(reply.ok, f"Patched reader describe ({label}) failed: {reply.to_dict()}")
                _require(
                    set(reply.to_dict()["result"]["commands"]) == {"read", "set"},
                    f"Monkeypatch on {label}._INSTANCE_OPTICAL_COMMANDS ignored: {set(reply.to_dict()['result']['commands'])}",
                )
            _require(
                instance_describe._INSTANCE_OPTICAL_COMMANDS is orig_optical
                and instance_tables._INSTANCE_OPTICAL_COMMANDS is orig_optical,
                f"Patching {label} mutated _INSTANCE_OPTICAL_COMMANDS global",
            )

        # 3) monkeypatch core._describe
        describe_hits = []

        def spy_describe(sess, dev, name):
            describe_hits.append((dev, name))
            return orig_describe(sess, dev, name)

        with patch.object(core, "_describe", spy_describe):
            instance_describe._describe_instance(session, "flex")
            _require(describe_hits == [("flex", None)], f"core._describe monkeypatch not invoked: {describe_hits}")


def check_request_parse_and_batch_regression() -> None:
    """请求信封拆解、参数规范化、批处理行解析与负例校验回归。"""
    # 1) 信封提取与保留前缀/重复 ID/非法开关拦截
    env_ok = request_parse._envelope(["--json", "--request-id", "usr-1", "read", "flex", "state"])
    _require(env_ok.error is None and env_ok.request_id == "usr-1" and env_ok.tokens == ["read", "flex", "state"],
             f"Unexpected envelope: {env_ok}")
    _require(env_ok.command == "read", f"Unexpected envelope command: {env_ok.command}")

    env_reserved = request_parse._envelope(["--request-id", "req-auto-1", "task"])
    _require(isinstance(env_reserved.error, ValidationError), f"Reserved prefix not rejected: {env_reserved}")

    env_dup = request_parse._envelope(["--request-id", "u1", "--request-id", "u2", "task"])
    _require(isinstance(env_dup.error, ValidationError), f"Duplicate request-id not rejected: {env_dup}")

    env_bad_dry = request_parse._envelope(["batch", "--dry_run", "--text", "lab task\n"])
    _require(isinstance(env_bad_dry.error, ValidationError), f"--dry_run not rejected: {env_bad_dry}")

    # 2) 参数规范化、批处理行解析、重复 JSON 键拒绝与 dry-run 闭环
    scenario_path = ROOT / "examples" / "preview.toml"
    with closing(Session(scenario_path)) as session:
        req = core._request(
            session,
            core._envelope([
                "call", "flex", "transfer", "--source", "dye", "--targets", "A1",
                "--volume", "50uL", "--tip", "new",
            ]),
        )
        req_sub = request_parse._request(
            session,
            request_parse._envelope([
                "call", "flex", "transfer", "--source", "dye", "--targets", "A1",
                "--volume", "50uL", "--tip", "new",
            ]),
        )
        _require(req == req_sub and req.command == "call" and req.arguments["values"]["volume"] == 50.0,
                 f"Request normalization mismatch: {req} vs {req_sub}")

        dup_rejected = False
        try:
            request_parse._json('{"a": 1, "a": 2}', "args")
        except ValidationError:
            dup_rejected = True
        _require(dup_rejected, "Duplicate JSON key was not rejected")

        batch_text = (
            "# comment line\n\n"
            "lab read flex\n"
            "call flex transfer --source dye --targets A1 --volume 50uL --tip new\n"
        )
        frames = request_parse._batch_lines(session, batch_text)
        _require(len(frames) == 2 and frames[0][1].command == "read" and frames[1][1].command == "call",
                 f"Unexpected batch frames: {frames}")

        forbidden_rejected = False
        try:
            request_parse._batch_lines(session, "lab submit --answer '{}'\n")
        except ValidationError:
            forbidden_rejected = True
        _require(forbidden_rejected, "submit inside batch was not rejected")

        dry = Core.execute(session, ["batch", "--dry-run", "--text", batch_text], interface="cli")
        _require(dry.ok, f"batch --dry-run failed: {dry.to_dict()}")


def check_request_parse_monkeypatch_facade() -> None:
    """对 core.<symbol>（_normalize / _COMMANDS / _ACTION_OPTIONS）打 monkeypatch 经薄门面生效且零污染。"""
    orig_norm = request_parse._normalize
    orig_cmds = request_parse._COMMANDS
    orig_opts = core._ACTION_OPTIONS

    scenario_path = ROOT / "examples" / "preview.toml"
    with closing(Session(scenario_path)) as session:
        # 1) monkeypatch core._normalize
        norm_hits = []

        def spy_normalize(sess, command, tokens, *, catalog=None):
            norm_hits.append(command)
            return orig_norm(sess, command, tokens, catalog=catalog)

        with patch.object(core, "_normalize", spy_normalize):
            reply = Core.execute(session, ["read", "flex"], interface="cli")
            _require(reply.ok and norm_hits == ["read"], f"core._normalize monkeypatch failed: {norm_hits}")
            _require(request_parse._normalize is orig_norm, "Patching core mutated request_parse._normalize")

        # 2) monkeypatch core._COMMANDS
        with patch.object(core, "_COMMANDS", {"read": "read DEVICE"}):
            env = request_parse._Envelope(["task"])
            _require(env.command == "unknown", f"core._COMMANDS monkeypatch ignored: {env.command}")
            _require(request_parse._COMMANDS is orig_cmds, "Patching core mutated request_parse._COMMANDS")

        # 3) monkeypatch core._ACTION_OPTIONS
        with patch.object(core, "_ACTION_OPTIONS", {}):
            bad_action = False
            try:
                request_parse._normalize(session, "describe", ["flex", "read"])
            except UnsupportedAction:
                bad_action = True
            _require(bad_action, "core._ACTION_OPTIONS monkeypatch ignored by request_parse._normalize")
            _require(core._ACTION_OPTIONS == {}, "Patch context anomaly")
        _require(core._ACTION_OPTIONS is orig_opts, "core._ACTION_OPTIONS was not restored")

        # 4) monkeypatch parse_quantity on core AND on units (regression for cli_wait_split)
        orig_pq = request_parse.parse_quantity
        pq_core_hits = []

        def spy_pq_core(*args, **kwargs):
            pq_core_hits.append(args[:2])
            return orig_pq(*args, **kwargs)

        with patch.object(core, "parse_quantity", spy_pq_core):
            val = request_parse._positive_time("10s", "duration")
            _require(val == 10.0 and pq_core_hits == [("10s", "s")],
                     f"core.parse_quantity monkeypatch ignored: {pq_core_hits}")
            _require(request_parse.parse_quantity is orig_pq, "Patching core mutated request_parse.parse_quantity")

        pq_units_hits = []

        def spy_pq_units(*args, **kwargs):
            pq_units_hits.append(args[:2])
            return orig_pq(*args, **kwargs)

        with patch.object(units, "parse_quantity", spy_pq_units):
            val = request_parse._number("volume", "25uL", {"type": "number", "unit": "uL"})
            _require(val == 25.0 and pq_units_hits == [("25uL", "uL")],
                     f"units.parse_quantity monkeypatch ignored: {pq_units_hits}")
            _require(request_parse.parse_quantity is orig_pq, "Patching units mutated request_parse.parse_quantity")

    # 5) importlib.reload(core) 保持全量导出与 _ORIGINALS 完整
    reloaded = importlib.reload(core)
    _require(_EXPECTED_CORE_SYMBOLS <= set(dir(reloaded)), "importlib.reload(core) lost exported symbols")


def main() -> None:
    checks = (
        ("cold_imports_and_no_cycle", check_cold_imports_and_no_cycle),
        ("symbol_reexports_and_fingerprint", check_symbol_reexports_and_fingerprint),
        ("multi_device_describe_instance_snapshots", check_multi_device_describe_instance_snapshots),
        ("core_monkeypatch_facade", check_core_monkeypatch_facade),
        ("request_parse_and_batch_regression", check_request_parse_and_batch_regression),
        ("request_parse_monkeypatch_facade", check_request_parse_monkeypatch_facade),
    )
    for name, fn in checks:
        fn()
        print(f"PASS {name}")
    print(f"OK: {len(checks)}/{len(checks)} cli core split checks passed")


if __name__ == "__main__":
    main()
