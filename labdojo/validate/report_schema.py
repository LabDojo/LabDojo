"""Report schema normalization, validation, JSON IO, and view-model builder.

Supports both ``RunReport`` and ``ComparisonReport`` (as frozen dataclasses or
plain JSON-compatible mappings) and produces deterministic, strictly validated
view models consumed by ``labdojo.validate.report_html``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import is_dataclass
import json
import math
from pathlib import Path
from typing import Any

from .compare import resolve_case_rule_diff
from .contract import (
    ALL_FAULT_TYPES,
    ALL_LIFECYCLE_STAGES,
    DIFF_CATEGORIES,
    EXIT_INCONCLUSIVE,
    EXIT_PASS,
    EXIT_VIOLATION,
    VALIDATE_SCHEMA_VERSION,
    ComparisonReport,
    RunReport,
)

VALID_REPORT_KINDS: tuple[str, ...] = ("run", "comparison")
VALID_VERDICTS: tuple[str, ...] = ("PASS", "FAIL", "INCONCLUSIVE")
VALID_EXIT_CODES: tuple[int, ...] = (EXIT_PASS, EXIT_VIOLATION, EXIT_INCONCLUSIVE)
PRIMARY_VIOLATION_CATEGORIES: tuple[str, ...] = (
    "world_invariant",
    "scheduler_behavior",
    "final_goal",
    "coverage_evidence",
)

LIFECYCLE_DISPLAY_STAGES: tuple[tuple[str, str, str], ...] = (
    ("request_received", "received", "已接收"),
    ("action_started", "started", "已启动"),
    ("action_effective", "effective", "已生效"),
    ("action_completed", "completed", "已完成"),
    ("receipt_sent", "receipt_sent", "回执发出"),
    ("client_confirmed", "confirmed", "客户端确认"),
)

FAULT_LABELS: dict[str, str] = {
    "device_busy": "设备忙碌",
    "position_occupied": "工位占用冲突",
    "device_offline": "设备离线",
    "request_lost": "请求丢失",
    "receipt_lost": "回执丢失",
    "response_delay": "响应延迟",
    "duplicate_request": "重复请求",
    "uncertain_state": "载具状态不确定",
}

DIFF_LABELS: dict[str, str] = {
    "regression": "新增问题",
    "existing_issue": "既有问题",
    "fixed": "已修复",
    "unchanged_pass": "稳定通过",
    "incomparable": "不可比",
}

VIOLATION_CATEGORY_META: dict[str, dict[str, str]] = {
    "world_invariant": {
        "title": "物理世界不变量",
        "code": "world_invariant",
        "default_fix": "检查载具唯一性与工位占用互锁，在执行搬运或作业前先确认当前板位与设备空闲状态。",
    },
    "scheduler_behavior": {
        "title": "调度器行为规范",
        "code": "scheduler_behavior",
        "default_fix": "在回执丢失、超时、不确定状态或重启恢复后先调用只读状态查询核对实况，禁止盲目重发写指令。",
    },
    "final_goal": {
        "title": "终态目标验收",
        "code": "final_goal",
        "default_fix": "核对流程编排与异常恢复分支，确保所有受测载具在收敛后到达场景约定的目标工位。",
    },
    "coverage_evidence": {
        "title": "故障覆盖证据",
        "code": "coverage_evidence",
        "default_fix": "核对用例执行路径与故障注入规则匹配条件，确保每项必测故障均被真实触发并产生可复核证据。",
    },
    "timing_bound": {
        "title": "时序与预算边界",
        "code": "timing_bound",
        "default_fix": "检查重试退避策略、异步等待超时阈值与任务截止调度，避免仿真耗时或尝试次数越界。",
    },
}


def _to_plain_json(value: Any) -> Any:
    """Recursively convert dataclasses, mappings, and sequences into JSON primitives."""
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Non-finite float value is not allowed in report payload: {value!r}")
        return value
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        if hasattr(value, "to_dict") and callable(value.to_dict):
            return _to_plain_json(value.to_dict())
        raise TypeError(f"Unsupported dataclass without to_dict(): {type(value).__name__}")
    if isinstance(value, Mapping):
        return {str(k): _to_plain_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_plain_json(item) for item in value]
    raise TypeError(f"Unsupported value type in report payload: {type(value).__name__}")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _infer_report_kind(raw: Mapping[str, Any]) -> str:
    explicit = raw.get("report_kind")
    if explicit is not None:
        return str(explicit)
    if "baseline" in raw and "candidate" in raw:
        return "comparison"
    if "metadata" in raw or "cases" in raw:
        return "run"
    raise ValueError("Unable to infer report_kind; expected 'run' or 'comparison'")


def _normalize_run_dict(raw: Mapping[str, Any]) -> dict[str, Any]:
    data = _to_plain_json(raw)
    if not isinstance(data, dict):
        raise ValueError("Run report payload must be a mapping")
    data["report_kind"] = "run"
    data.setdefault("schema_version", VALIDATE_SCHEMA_VERSION)

    raw_cases = data.get("cases")
    if isinstance(raw_cases, list):
        normalized_cases: list[dict[str, Any]] = []
        for item in raw_cases:
            if not isinstance(item, dict):
                normalized_cases.append(item)
                continue
            case_copy = dict(item)
            case_copy.setdefault("category", "general")
            case_copy.setdefault("required", True)
            case_copy.setdefault("sim_time_s", 0.0)
            case_copy.setdefault("wall_time_ms", 0.0)
            case_copy.setdefault("event_digest", "")
            case_copy.setdefault("final_carrier_slots", {})
            case_copy.setdefault("fault_evidence", [])
            case_copy.setdefault("violations", [])
            case_copy.setdefault("events", [])
            case_copy.setdefault("event_count", len(case_copy["events"]) if isinstance(case_copy["events"], list) else 0)
            case_copy.setdefault("first_wrong_decision", None)
            case_copy.setdefault("metadata", {})
            normalized_cases.append(case_copy)
        data["cases"] = normalized_cases

    cases_list = data.get("cases") if isinstance(data.get("cases"), list) else []
    if "summary" not in data:
        total = len(cases_list)
        passed = sum(1 for c in cases_list if isinstance(c, dict) and c.get("verdict") == "PASS")
        failed = sum(1 for c in cases_list if isinstance(c, dict) and c.get("verdict") == "FAIL")
        inconclusive = sum(1 for c in cases_list if isinstance(c, dict) and c.get("verdict") == "INCONCLUSIVE")
        data["summary"] = {
            "total_cases": total,
            "passed_cases": passed,
            "failed_cases": failed,
            "inconclusive_cases": inconclusive,
            "pass_rate": (passed / total) if total else 0.0,
        }
    else:
        if not isinstance(data["summary"], dict):
            raise ValueError("summary must be a mapping")
        summary = dict(data["summary"])
        for count_key, default in (
            ("total_cases", len(cases_list)),
            ("passed_cases", 0),
            ("failed_cases", 0),
            ("inconclusive_cases", 0),
        ):
            val = summary.get(count_key, default)
            # Validate before deriving the pass rate; int() would silently
            # truncate fractions and accept booleans or numeric strings.
            if not _is_int(val) or val < 0:
                raise ValueError(f"summary.{count_key} must be a non-negative integer")
            summary[count_key] = val
        total = summary["total_cases"]
        passed = summary["passed_cases"]
        if passed + summary["failed_cases"] + summary["inconclusive_cases"] > total:
            raise ValueError(
                "summary.passed_cases + summary.failed_cases + summary.inconclusive_cases "
                "cannot exceed summary.total_cases"
            )
        expected_rate = (passed / total) if total else 0.0
        rate = summary.get("pass_rate")
        if rate is not None:
            if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not 0 <= rate <= 1:
                raise ValueError("summary.pass_rate must be a number between 0 and 1")
            if not math.isclose(rate, expected_rate):
                raise ValueError("summary.pass_rate must match summary.passed_cases / summary.total_cases")
        summary["pass_rate"] = expected_rate
        data["summary"] = summary

    if "expected_case_ids" not in data:
        data["expected_case_ids"] = [
            str(c["case_id"]) for c in cases_list if isinstance(c, dict) and "case_id" in c
        ]
    data.setdefault("fault_coverage", {})
    data.setdefault("replay_command", "")

    metadata = data.get("metadata")
    if isinstance(metadata, dict):
        meta_copy = dict(metadata)
        meta_copy.setdefault("validate_engine_version", "")
        meta_copy.setdefault("schema_version", data["schema_version"])
        meta_copy.setdefault("created_utc", "")
        meta_copy.setdefault("parameter_snapshot", {})
        meta_copy.setdefault("uncovered_boundaries", [])
        data["metadata"] = meta_copy

    return data


def _normalize_comparison_dict(raw: Mapping[str, Any]) -> dict[str, Any]:
    data = _to_plain_json(raw)
    if not isinstance(data, dict):
        raise ValueError("Comparison report payload must be a mapping")
    data["report_kind"] = "comparison"
    data.setdefault("schema_version", VALIDATE_SCHEMA_VERSION)

    if isinstance(data.get("baseline"), Mapping):
        data["baseline"] = _normalize_run_dict(data["baseline"])
    if isinstance(data.get("candidate"), Mapping):
        data["candidate"] = _normalize_run_dict(data["candidate"])

    case_diffs = data.get("case_diffs")
    if isinstance(case_diffs, list):
        normalized_diffs: list[dict[str, Any]] = []
        for item in case_diffs:
            if not isinstance(item, dict):
                normalized_diffs.append(item)
                continue
            diff_copy = dict(item)
            diff_copy.setdefault("category", "general")
            diff_copy.setdefault("baseline_violations", [])
            diff_copy.setdefault("candidate_violations", [])
            diff_copy.setdefault("first_divergence", None)
            diff_copy.setdefault("notes", "")
            normalized_diffs.append(diff_copy)
        data["case_diffs"] = normalized_diffs

    diffs_list = data.get("case_diffs") if isinstance(data.get("case_diffs"), list) else []
    raw_counts = data.get("counts")
    counts: dict[str, int] = {cat: 0 for cat in DIFF_CATEGORIES}
    if isinstance(raw_counts, dict):
        for key, value in raw_counts.items():
            counts[str(key)] = int(value) if _is_int(value) else value
    else:
        for item in diffs_list:
            if isinstance(item, dict):
                cat = str(item.get("diff_category", ""))
                if cat:
                    counts[cat] = counts.get(cat, 0) + 1
    data["counts"] = counts
    data.setdefault("replay_command", "")
    return data


def _validate_run_payload(data: Mapping[str, Any], *, prefix: str = "") -> None:
    p = f"{prefix}." if prefix else ""
    verdict = data.get("verdict")
    if verdict not in VALID_VERDICTS:
        raise ValueError(f"{p}verdict must be one of {VALID_VERDICTS}, got {verdict!r}")

    exit_code = data.get("exit_code")
    if not _is_int(exit_code) or exit_code not in VALID_EXIT_CODES:
        raise ValueError(f"{p}exit_code must be one of {VALID_EXIT_CODES}, got {exit_code!r}")

    metadata = data.get("metadata")
    if not isinstance(metadata, Mapping):
        raise ValueError(f"{p}metadata must be a mapping")

    required_meta_str = (
        "run_id",
        "suite_id",
        "suite_digest",
        "scheduler_name",
        "scheduler_version",
        "transport",
        "adapter_name",
        "adapter_digest",
        "sim_evaluation_version",
        "source_commit",
        "parameter_snapshot_digest",
    )
    for field_name in required_meta_str:
        val = metadata.get(field_name)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"{p}metadata.{field_name} must be a non-empty string")
    if not _is_int(metadata.get("seed")):
        raise ValueError(f"{p}metadata.seed must be an integer")

    summary = data.get("summary")
    if not isinstance(summary, Mapping):
        raise ValueError(f"{p}summary must be a mapping")
    for count_key in ("total_cases", "passed_cases", "failed_cases", "inconclusive_cases"):
        val = summary.get(count_key)
        if not _is_int(val) or val < 0:
            raise ValueError(f"{p}summary.{count_key} must be a non-negative integer")

    fault_coverage = data.get("fault_coverage")
    if not isinstance(fault_coverage, Mapping):
        raise ValueError(f"{p}fault_coverage must be a mapping")

    cases = data.get("cases")
    if not isinstance(cases, list):
        raise ValueError(f"{p}cases must be a list")
    for idx, case in enumerate(cases):
        if not isinstance(case, Mapping):
            raise ValueError(f"{p}cases[{idx}] must be a mapping")
        for req_str in ("case_id", "title", "transport"):
            if not isinstance(case.get(req_str), str) or not str(case.get(req_str)).strip():
                raise ValueError(f"{p}cases[{idx}].{req_str} must be a non-empty string")
        if case.get("verdict") not in VALID_VERDICTS:
            raise ValueError(f"{p}cases[{idx}].verdict invalid: {case.get('verdict')!r}")
        if not _is_int(case.get("exit_code")) or case.get("exit_code") not in VALID_EXIT_CODES:
            raise ValueError(f"{p}cases[{idx}].exit_code invalid: {case.get('exit_code')!r}")
        if not isinstance(case.get("events", []), list):
            raise ValueError(f"{p}cases[{idx}].events must be a list")
        if not isinstance(case.get("violations", []), list):
            raise ValueError(f"{p}cases[{idx}].violations must be a list")
        if not isinstance(case.get("fault_evidence", []), list):
            raise ValueError(f"{p}cases[{idx}].fault_evidence must be a list")


def _validate_comparison_payload(data: Mapping[str, Any]) -> None:
    verdict = data.get("verdict")
    if verdict not in VALID_VERDICTS:
        raise ValueError(f"verdict must be one of {VALID_VERDICTS}, got {verdict!r}")

    exit_code = data.get("exit_code")
    if not _is_int(exit_code) or exit_code not in VALID_EXIT_CODES:
        raise ValueError(f"exit_code must be one of {VALID_EXIT_CODES}, got {exit_code!r}")

    comparability = data.get("comparability")
    if not isinstance(comparability, Mapping):
        raise ValueError("comparability must be a mapping")
    if not isinstance(comparability.get("comparable"), bool):
        raise ValueError("comparability.comparable must be a boolean")
    if not isinstance(comparability.get("mismatches", []), list):
        raise ValueError("comparability.mismatches must be a list")

    baseline = data.get("baseline")
    candidate = data.get("candidate")
    if not isinstance(baseline, Mapping):
        raise ValueError("baseline must be a run report mapping")
    if not isinstance(candidate, Mapping):
        raise ValueError("candidate must be a run report mapping")
    _validate_run_payload(baseline, prefix="baseline")
    _validate_run_payload(candidate, prefix="candidate")

    case_diffs = data.get("case_diffs")
    if not isinstance(case_diffs, list):
        raise ValueError("case_diffs must be a list")
    for idx, diff in enumerate(case_diffs):
        if not isinstance(diff, Mapping):
            raise ValueError(f"case_diffs[{idx}] must be a mapping")
        if not isinstance(diff.get("case_id"), str) or not str(diff.get("case_id")).strip():
            raise ValueError(f"case_diffs[{idx}].case_id must be a non-empty string")
        diff_cat = diff.get("diff_category")
        if diff_cat not in DIFF_CATEGORIES:
            raise ValueError(f"case_diffs[{idx}].diff_category must be one of {DIFF_CATEGORIES}, got {diff_cat!r}")

    counts = data.get("counts")
    if not isinstance(counts, Mapping):
        raise ValueError("counts must be a mapping")
    for k, v in counts.items():
        if not _is_int(v) or v < 0:
            raise ValueError(f"counts[{k!r}] must be a non-negative integer, got {v!r}")


def normalize_report_payload(report: RunReport | ComparisonReport | Mapping[str, Any]) -> dict[str, Any]:
    """Normalize a ``RunReport``, ``ComparisonReport``, or raw dict into canonical schema form."""
    if isinstance(report, RunReport):
        normalized = _normalize_run_dict(report.to_dict(include_events=True))
        return validate_report_payload(normalized)
    if isinstance(report, ComparisonReport):
        normalized = _normalize_comparison_dict(report.to_dict(include_events=True))
        return validate_report_payload(normalized)
    if isinstance(report, Mapping):
        kind = _infer_report_kind(report)
        if kind == "run":
            normalized = _normalize_run_dict(report)
        elif kind == "comparison":
            normalized = _normalize_comparison_dict(report)
        else:
            raise ValueError(f"Unsupported report_kind: {kind!r}")
        return validate_report_payload(normalized)
    raise TypeError(
        f"Expected RunReport, ComparisonReport, or Mapping, got {type(report).__name__}"
    )


def validate_report_payload(data: RunReport | ComparisonReport | Mapping[str, Any]) -> dict[str, Any]:
    """Validate a report payload strictly and return a normalized dict copy."""
    if isinstance(data, (RunReport, ComparisonReport)):
        return normalize_report_payload(data)
    if not isinstance(data, Mapping):
        raise ValueError(f"Report payload must be a mapping, got {type(data).__name__}")

    kind = _infer_report_kind(data)
    if kind not in VALID_REPORT_KINDS:
        raise ValueError(f"report_kind must be one of {VALID_REPORT_KINDS}, got {kind!r}")

    if kind == "run":
        normalized = _normalize_run_dict(data)
        _validate_run_payload(normalized)
        return normalized

    normalized = _normalize_comparison_dict(data)
    _validate_comparison_payload(normalized)
    return normalized


def load_report_json(path: str | Path) -> dict[str, Any]:
    """Load, normalize, and validate a JSON report file."""
    file_path = Path(path)
    raw = json.loads(file_path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError(f"Report JSON root in {file_path} must be an object")
    return validate_report_payload(raw)


def write_report_json(
    report: RunReport | ComparisonReport | Mapping[str, Any],
    path: str | Path,
) -> Path:
    """Validate and write a deterministic UTF-8 JSON report file."""
    payload = normalize_report_payload(report)
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n"
    out_path.write_text(rendered, encoding="utf-8")
    return out_path


def _derive_event_lifecycle(event: Mapping[str, Any]) -> dict[str, bool]:
    """Resolve the 6 explicit lifecycle booleans for a structured validation event."""
    payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
    embedded = payload.get("lifecycle")
    if isinstance(embedded, Mapping) and any(stage in embedded for stage in ALL_LIFECYCLE_STAGES):
        flags = {stage: bool(embedded.get(stage, False)) for stage in ALL_LIFECYCLE_STAGES}
        if event.get("delivered") is False:
            flags["receipt_sent"] = False
            if event.get("client_confirmed") is not True:
                flags["client_confirmed"] = False
        if event.get("client_confirmed") is True:
            flags["client_confirmed"] = True
        return flags

    stage_name = str(payload.get("lifecycle_stage") or "").strip()
    stage_order = {name: idx + 1 for idx, name in enumerate(ALL_LIFECYCLE_STAGES)}
    stage_rank = stage_order.get(stage_name, 0)

    ev_type = str(event.get("event_type") or "").lower()
    if stage_rank == 0 and ev_type in stage_order:
        stage_rank = stage_order[ev_type]

    accepted = event.get("accepted")
    effective = event.get("effective")
    delivered = event.get("delivered")
    confirmed = event.get("client_confirmed")
    error_code = event.get("error_code")

    is_operation_event = bool(event.get("operation")) or ev_type in (
        "operation_called",
        "operation_result",
        "operation_completed",
        "request_received",
        "action_started",
        "action_effective",
        "action_completed",
        "receipt_sent",
        "client_confirmed",
        "job_submitted",
        "job_started",
        "job_completed",
    )

    confirmed_flag = (confirmed is True) or bool(payload.get("client_confirmed")) or stage_rank >= 6
    receipt_flag = (
        False
        if delivered is False
        else (delivered is True or bool(payload.get("receipt_sent")) or confirmed_flag or stage_rank >= 5)
    )
    effective_flag = (
        False
        if effective is False
        else (
            effective is True
            or bool(payload.get("action_effective"))
            or stage_rank >= 3
            or ev_type in ("action_effective", "action_completed", "job_completed")
        )
    )
    completed_flag = (
        bool(payload.get("action_completed"))
        or stage_rank >= 4
        or ev_type in ("action_completed", "job_completed")
        or (effective_flag and ev_type not in ("action_effective", "job_running", "job_started"))
        or (receipt_flag and effective_flag)
    )
    started_flag = (
        bool(payload.get("action_started"))
        or stage_rank >= 2
        or effective_flag
        or completed_flag
        or (accepted is True and error_code is None and is_operation_event)
    )
    received_flag = (
        False
        if (accepted is False and event.get("fault_type") == "request_lost")
        else (
            bool(payload.get("request_received"))
            or stage_rank >= 1
            or accepted is True
            or started_flag
            or effective_flag
            or receipt_flag
            or confirmed_flag
            or (is_operation_event and event.get("fault_type") != "request_lost")
        )
    )

    return {
        "request_received": bool(received_flag),
        "action_started": bool(started_flag),
        "action_effective": bool(effective_flag),
        "action_completed": bool(completed_flag),
        "receipt_sent": bool(receipt_flag),
        "client_confirmed": bool(confirmed_flag),
    }


def _extract_fix_suggestion(violation: Mapping[str, Any]) -> str:
    details = violation.get("details") if isinstance(violation.get("details"), Mapping) else {}
    for key in ("fix", "recommendation", "remediation", "suggestion"):
        val = details.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    category = str(violation.get("category") or "scheduler_behavior")
    meta = VIOLATION_CATEGORY_META.get(category)
    if meta is not None:
        return meta["default_fix"]
    return "复核违规事件上下文与对应规则契约，修正调度器或适配器处理逻辑后重跑验证。"


def _build_fault_coverage_items(
    primary_run: Mapping[str, Any],
    baseline_run: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Aggregate fault coverage across all 8 canonical fault types plus any extras."""

    def _collect_run_faults(run_data: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
        stats: dict[str, dict[str, Any]] = {}
        raw_cov = run_data.get("fault_coverage") if isinstance(run_data.get("fault_coverage"), Mapping) else {}
        for ft, entry in raw_cov.items():
            ft_key = str(ft)
            e = entry if isinstance(entry, Mapping) else {}
            triggered_raw = (
                e.get("triggered_count")
                if e.get("triggered_count") is not None
                else e.get("triggered", e.get("triggers", e.get("count", 0)))
            )
            required_raw = (
                e.get("required")
                if e.get("required") is not None
                else e.get("required_rules", e.get("expected", e.get("rules", 0)))
            )
            satisfied_raw = (
                e.get("satisfied")
                if e.get("satisfied") is not None
                else e.get("satisfied_rules", None)
            )
            stats[ft_key] = {
                "summary_triggered": int(triggered_raw or 0),
                "summary_required": int(required_raw or 0),
                "summary_satisfied": int(satisfied_raw) if satisfied_raw is not None else None,
                "case_triggered_sum": 0,
                "case_required_rules": 0,
                "case_satisfied_rules": 0,
                "cases": [],
            }

        for case in run_data.get("cases", []):
            if not isinstance(case, Mapping):
                continue
            cid = str(case.get("case_id", ""))
            for fe in case.get("fault_evidence", []):
                if not isinstance(fe, Mapping):
                    continue
                ft_key = str(fe.get("fault_type", ""))
                if not ft_key:
                    continue
                bucket = stats.setdefault(
                    ft_key,
                    {
                        "summary_triggered": 0,
                        "summary_required": 0,
                        "summary_satisfied": None,
                        "case_triggered_sum": 0,
                        "case_required_rules": 0,
                        "case_satisfied_rules": 0,
                        "cases": [],
                    },
                )
                t_count = int(fe.get("triggered_count", 0))
                req = bool(fe.get("required", True))
                sat = bool(fe.get("satisfied", (not req) or t_count > 0))
                bucket["case_triggered_sum"] += t_count
                if req:
                    bucket["case_required_rules"] += 1
                    if sat:
                        bucket["case_satisfied_rules"] += 1
                bucket["cases"].append(
                    {
                        "case_id": cid,
                        "fault_id": str(fe.get("fault_id", "")),
                        "required": req,
                        "triggered_count": t_count,
                        "satisfied": sat,
                    }
                )
        return stats

    primary_stats = _collect_run_faults(primary_run)
    baseline_stats = _collect_run_faults(baseline_run) if baseline_run is not None else {}

    ordered_types: list[str] = list(ALL_FAULT_TYPES)
    for extra in sorted(set(primary_stats.keys()) | set(baseline_stats.keys())):
        if extra not in ordered_types:
            ordered_types.append(extra)

    items: list[dict[str, Any]] = []
    for ft in ordered_types:
        st = primary_stats.get(ft, {})
        triggered = max(int(st.get("summary_triggered", 0)), int(st.get("case_triggered_sum", 0)))
        required_rules = max(int(st.get("summary_required", 0)), int(st.get("case_required_rules", 0)))
        if st.get("case_required_rules", 0) > 0:
            satisfied_rules = int(st.get("case_satisfied_rules", 0))
        elif st.get("summary_satisfied") is not None:
            satisfied_rules = int(st["summary_satisfied"])
        else:
            satisfied_rules = required_rules if (required_rules > 0 and triggered > 0) else 0

        if required_rules > 0 and satisfied_rules >= required_rules and triggered > 0:
            status = "satisfied"
            status_label = "已触发达标"
        elif required_rules > 0:
            status = "missing"
            status_label = "必测未触发"
        elif triggered > 0:
            status = "observed"
            status_label = "已观测触发"
        else:
            status = "untriggered"
            status_label = "未触发"

        base_st = baseline_stats.get(ft, {})
        baseline_triggered = (
            max(int(base_st.get("summary_triggered", 0)), int(base_st.get("case_triggered_sum", 0)))
            if baseline_run is not None
            else None
        )

        case_refs = st.get("cases", [])
        unique_case_ids = list(dict.fromkeys(c["case_id"] for c in case_refs if c.get("case_id")))
        items.append(
            {
                "fault_type": ft,
                "label": FAULT_LABELS.get(ft, ft),
                "triggered_count": triggered,
                "required_rules": required_rules,
                "satisfied_rules": satisfied_rules,
                "status": status,
                "status_label": status_label,
                "covered_cases": unique_case_ids,
                "evidence_entries": case_refs,
                "baseline_triggered_count": baseline_triggered,
            }
        )
    return items


def _build_timeline_events(case: Mapping[str, Any]) -> list[dict[str, Any]]:
    violation_seqs = {
        int(v["event_seq"])
        for v in case.get("violations", [])
        if isinstance(v, Mapping) and _is_int(v.get("event_seq"))
    }
    timeline: list[dict[str, Any]] = []
    for raw_ev in case.get("events", []):
        if not isinstance(raw_ev, Mapping):
            continue
        lifecycle = _derive_event_lifecycle(raw_ev)
        ev_seq = int(raw_ev.get("event_seq", 0))
        fault_type = raw_ev.get("fault_type")
        fault_id = raw_ev.get("fault_id")
        is_fault = bool(fault_type or fault_id or "fault" in str(raw_ev.get("event_type", "")).lower())
        timeline.append(
            {
                "event_seq": ev_seq,
                "sim_time_s": float(raw_ev.get("sim_time_s", 0.0)),
                "wall_time_s": float(raw_ev.get("wall_time_s", 0.0)),
                "caller": str(raw_ev.get("caller", "")),
                "transport": str(raw_ev.get("transport", case.get("transport", "python"))),
                "event_type": str(raw_ev.get("event_type", "")),
                "operation": raw_ev.get("operation"),
                "operation_id": raw_ev.get("operation_id"),
                "attempt_id": raw_ev.get("attempt_id"),
                "client_request_id": raw_ev.get("client_request_id"),
                "job_id": raw_ev.get("job_id"),
                "device_id": raw_ev.get("device_id"),
                "carrier_id": raw_ev.get("carrier_id"),
                "accepted": raw_ev.get("accepted"),
                "effective": raw_ev.get("effective"),
                "delivered": raw_ev.get("delivered"),
                "client_confirmed": raw_ev.get("client_confirmed"),
                "fault_id": fault_id,
                "fault_type": fault_type,
                "error_code": raw_ev.get("error_code"),
                "is_fault": is_fault,
                "is_violation": ev_seq in violation_seqs,
                "lifecycle": lifecycle,
                "payload": dict(raw_ev.get("payload", {})) if isinstance(raw_ev.get("payload"), Mapping) else {},
            }
        )
    timeline.sort(key=lambda item: item["event_seq"])
    return timeline


def _build_reproducibility_block(meta: Mapping[str, Any], *, label: str) -> dict[str, Any]:
    return {
        "label": label,
        "run_id": str(meta.get("run_id", "")),
        "suite_id": str(meta.get("suite_id", "")),
        "suite_digest": str(meta.get("suite_digest", "")),
        "seed": int(meta.get("seed", 0)),
        "sim_evaluation_version": str(meta.get("sim_evaluation_version", "")),
        "source_commit": str(meta.get("source_commit", "")),
        "parameter_snapshot_digest": str(meta.get("parameter_snapshot_digest", "")),
        "adapter_name": str(meta.get("adapter_name", "")),
        "adapter_digest": str(meta.get("adapter_digest", "")),
        "scheduler_name": str(meta.get("scheduler_name", "")),
        "scheduler_version": str(meta.get("scheduler_version", "")),
        "transport": str(meta.get("transport", "")),
        "validate_engine_version": str(meta.get("validate_engine_version") or "unknown"),
        "schema_version": str(meta.get("schema_version", VALIDATE_SCHEMA_VERSION)),
        "created_utc": str(meta.get("created_utc", "")),
    }


def build_report_view_model(
    report: RunReport | ComparisonReport | Mapping[str, Any],
) -> dict[str, Any]:
    """Build the complete normalized view model powering all 9 HTML report modules."""
    payload = normalize_report_payload(report)
    kind = payload["report_kind"]
    is_comparison = kind == "comparison"

    primary_run = payload["candidate"] if is_comparison else payload
    baseline_run = payload["baseline"] if is_comparison else None
    primary_meta = primary_run["metadata"]
    baseline_meta = baseline_run["metadata"] if baseline_run is not None else None

    primary_summary = primary_run["summary"]
    total_cases = int(primary_summary["total_cases"])
    passed_cases = int(primary_summary["passed_cases"])
    failed_cases = int(primary_summary["failed_cases"])
    inconclusive_cases = int(primary_summary["inconclusive_cases"])
    pass_rate = float(primary_summary.get("pass_rate", (passed_cases / total_cases) if total_cases else 0.0))

    diff_by_case: dict[str, dict[str, Any]] = {}
    if is_comparison:
        for diff in payload.get("case_diffs", []):
            diff_by_case[str(diff["case_id"])] = dict(diff)

    baseline_cases_by_id: dict[str, dict[str, Any]] = {}
    if baseline_run is not None:
        for bc in baseline_run.get("cases", []):
            baseline_cases_by_id[str(bc["case_id"])] = dict(bc)

    # Module 2: Scenarios and category breakdown
    scenario_rows: list[dict[str, Any]] = []
    category_buckets: dict[str, dict[str, Any]] = {}
    transports_seen: list[str] = []
    categories_seen: list[str] = []
    timelines: dict[str, dict[str, Any]] = {}
    total_events = 0
    total_violations = 0

    for case in primary_run.get("cases", []):
        cid = str(case["case_id"])
        cat = str(case.get("category", "general"))
        transport = str(case.get("transport", primary_meta.get("transport", "python")))
        if transport not in transports_seen:
            transports_seen.append(transport)
        if cat not in categories_seen:
            categories_seen.append(cat)

        fe_list = list(case.get("fault_evidence", []))
        fault_triggered_total = sum(int(fe.get("triggered_count", 0)) for fe in fe_list)
        fault_required_total = sum(1 for fe in fe_list if fe.get("required", True))
        fault_satisfied_total = sum(
            1
            for fe in fe_list
            if fe.get("required", True) and fe.get("satisfied", int(fe.get("triggered_count", 0)) > 0)
        )
        violations_list = list(case.get("violations", []))
        total_violations += len(violations_list)

        cand_timeline = _build_timeline_events(case)
        ev_count = max(int(case.get("event_count", 0)), len(cand_timeline))
        total_events += ev_count

        base_case = baseline_cases_by_id.get(cid)
        base_timeline = _build_timeline_events(base_case) if base_case is not None else []
        diff_entry = diff_by_case.get(cid)

        row = {
            "case_id": cid,
            "title": str(case["title"]),
            "category": cat,
            "transport": transport,
            "verdict": str(case["verdict"]),
            "exit_code": int(case["exit_code"]),
            "required": bool(case.get("required", True)),
            "seed": int(case.get("seed", primary_meta["seed"])),
            "sim_time_s": float(case.get("sim_time_s", 0.0)),
            "wall_time_ms": float(case.get("wall_time_ms", 0.0)),
            "event_count": ev_count,
            "event_digest": str(case.get("event_digest", "")),
            "fault_triggered_total": fault_triggered_total,
            "fault_required_total": fault_required_total,
            "fault_satisfied_total": fault_satisfied_total,
            "violation_count": len(violations_list),
            "final_carrier_slots": dict(case.get("final_carrier_slots", {})),
            "baseline_verdict": diff_entry.get("baseline_verdict") if diff_entry else (base_case.get("verdict") if base_case else None),
            "diff_category": diff_entry.get("diff_category") if diff_entry else None,
        }
        scenario_rows.append(row)

        bucket = category_buckets.setdefault(
            cat,
            {"category": cat, "total": 0, "passed": 0, "failed": 0, "inconclusive": 0},
        )
        bucket["total"] += 1
        if case["verdict"] == "PASS":
            bucket["passed"] += 1
        elif case["verdict"] == "FAIL":
            bucket["failed"] += 1
        else:
            bucket["inconclusive"] += 1

        timelines[cid] = {
            "case_id": cid,
            "title": str(case["title"]),
            "category": cat,
            "transport": transport,
            "verdict": str(case["verdict"]),
            "final_carrier_slots": dict(case.get("final_carrier_slots", {})),
            "events": cand_timeline,
            "baseline_events": base_timeline,
            "baseline_final_carrier_slots": dict(base_case.get("final_carrier_slots", {})) if base_case else {},
            "baseline_verdict": str(base_case["verdict"]) if base_case else None,
        }

    # Include baseline-only cases in comparison if any existed only in baseline
    if is_comparison and baseline_run is not None:
        known_ids = {row["case_id"] for row in scenario_rows}
        for cid, base_case in baseline_cases_by_id.items():
            if cid in known_ids:
                continue
            timelines[cid] = {
                "case_id": cid,
                "title": str(base_case["title"]),
                "category": str(base_case.get("category", "general")),
                "transport": str(base_case.get("transport", "python")),
                "verdict": "INCONCLUSIVE",
                "final_carrier_slots": {},
                "events": [],
                "baseline_events": _build_timeline_events(base_case),
                "baseline_final_carrier_slots": dict(base_case.get("final_carrier_slots", {})),
                "baseline_verdict": str(base_case["verdict"]),
            }

    category_stats: list[dict[str, Any]] = []
    for cat in categories_seen:
        b = category_buckets[cat]
        rate = (b["passed"] / b["total"]) if b["total"] else 0.0
        category_stats.append({**b, "pass_rate": rate})

    # Module 3: Fault coverage across all 8 canonical types
    fault_items = _build_fault_coverage_items(primary_run, baseline_run)
    fault_triggered_types = sum(1 for f in fault_items if f["triggered_count"] > 0)
    fault_required_rules_total = sum(int(f["required_rules"]) for f in fault_items)
    fault_satisfied_rules_total = sum(int(f["satisfied_rules"]) for f in fault_items)
    fault_missing_types = sum(1 for f in fault_items if f["status"] == "missing")

    # Module 4: Comparison section
    if is_comparison:
        comp_counts = {cat: int(payload["counts"].get(cat, 0)) for cat in DIFF_CATEGORIES}
        comp_diffs: list[dict[str, Any]] = []
        rule_counts = {"new": 0, "existing": 0, "fixed": 0}
        for diff in payload.get("case_diffs", []):
            div = diff.get("first_divergence")
            rule_diff = resolve_case_rule_diff(diff)
            for category in rule_counts:
                rule_counts[category] += len(rule_diff[f"{category}_blocking_rule_ids"])
            comp_diffs.append(
                {
                    **rule_diff,
                    "case_id": str(diff["case_id"]),
                    "title": str(diff.get("title", diff["case_id"])),
                    "category": str(diff.get("category", "general")),
                    "transport": str(diff.get("transport", primary_meta["transport"])),
                    "baseline_verdict": diff.get("baseline_verdict"),
                    "candidate_verdict": diff.get("candidate_verdict"),
                    "diff_category": str(diff["diff_category"]),
                    "diff_label": DIFF_LABELS.get(str(diff["diff_category"]), str(diff["diff_category"])),
                    "baseline_violation_count": len(diff.get("baseline_violations", [])),
                    "candidate_violation_count": len(diff.get("candidate_violations", [])),
                    "has_divergence": isinstance(div, Mapping),
                    "divergence_step": int(div["step_index"]) if isinstance(div, Mapping) and "step_index" in div else None,
                    "divergence_sim_time_s": float(div.get("sim_time_s", 0.0)) if isinstance(div, Mapping) else None,
                    "notes": str(diff.get("notes", "")),
                }
            )
        comparison_block: dict[str, Any] = {
            "enabled": True,
            "comparable": bool(payload["comparability"]["comparable"]),
            "mismatches": list(payload["comparability"].get("mismatches", [])),
            "counts": comp_counts,
            "baseline_scheduler": f"{baseline_meta['scheduler_name']} ({baseline_meta['scheduler_version']})",
            "candidate_scheduler": f"{primary_meta['scheduler_name']} ({primary_meta['scheduler_version']})",
            "baseline_pass_rate": float(baseline_run["summary"].get("pass_rate", 0.0)),
            "candidate_pass_rate": pass_rate,
            "baseline_passed": int(baseline_run["summary"]["passed_cases"]),
            "baseline_total": int(baseline_run["summary"]["total_cases"]),
            "case_diffs": comp_diffs,
            "rule_diff_counts": rule_counts,
        }
    else:
        comparison_block = {
            "enabled": False,
            "comparable": True,
            "mismatches": [],
            "counts": {cat: 0 for cat in DIFF_CATEGORIES},
            "baseline_scheduler": "",
            "candidate_scheduler": f"{primary_meta['scheduler_name']} ({primary_meta['scheduler_version']})",
            "baseline_pass_rate": None,
            "candidate_pass_rate": pass_rate,
            "baseline_passed": None,
            "baseline_total": None,
            "case_diffs": [],
            "rule_diff_counts": {"new": 0, "existing": 0, "fixed": 0},
        }

    # Module 5: First behavioral divergence
    divergences: list[dict[str, Any]] = []
    if is_comparison:
        for diff in payload.get("case_diffs", []):
            div = diff.get("first_divergence")
            if not isinstance(div, Mapping):
                continue
            cid = str(div.get("case_id", diff["case_id"]))
            base_case = baseline_cases_by_id.get(cid)
            cand_case = next((c for c in primary_run.get("cases", []) if str(c["case_id"]) == cid), None)
            divergences.append(
                {
                    "mode": "comparison",
                    "case_id": cid,
                    "title": str(diff.get("title", cid)),
                    "diff_category": str(diff["diff_category"]),
                    "diff_label": DIFF_LABELS.get(str(diff["diff_category"]), str(diff["diff_category"])),
                    "baseline_verdict": diff.get("baseline_verdict"),
                    "candidate_verdict": diff.get("candidate_verdict"),
                    "step_index": int(div.get("step_index", 0)),
                    "sim_time_s": float(div.get("sim_time_s", 0.0)),
                    "divergence_kind": str(div.get("divergence_kind", "behavioral_divergence")),
                    "reason": str(div.get("reason", "")),
                    "baseline_event": dict(div["baseline_event"]) if isinstance(div.get("baseline_event"), Mapping) else None,
                    "candidate_event": dict(div["candidate_event"]) if isinstance(div.get("candidate_event"), Mapping) else None,
                    "baseline_final_slots": dict(base_case.get("final_carrier_slots", {})) if base_case else {},
                    "candidate_final_slots": dict(cand_case.get("final_carrier_slots", {})) if cand_case else {},
                }
            )
    else:
        for case in primary_run.get("cases", []):
            fwd = case.get("first_wrong_decision")
            if not isinstance(fwd, Mapping):
                continue
            divergences.append(
                {
                    "mode": "single_run",
                    "case_id": str(case["case_id"]),
                    "title": str(case["title"]),
                    "diff_category": "single_run_violation",
                    "diff_label": "首个错误决策",
                    "baseline_verdict": None,
                    "candidate_verdict": str(case["verdict"]),
                    "step_index": int(fwd.get("step_index", fwd.get("event_seq", 0)) or 0),
                    "sim_time_s": float(fwd.get("sim_time_s", 0.0) or 0.0),
                    "divergence_kind": str(fwd.get("divergence_kind", fwd.get("rule_id", "wrong_decision"))),
                    "reason": str(fwd.get("reason", fwd.get("message", ""))),
                    "baseline_event": dict(fwd["expected_event"]) if isinstance(fwd.get("expected_event"), Mapping) else None,
                    "candidate_event": dict(fwd["actual_event"]) if isinstance(fwd.get("actual_event"), Mapping) else dict(fwd),
                    "baseline_final_slots": {},
                    "candidate_final_slots": dict(case.get("final_carrier_slots", {})),
                }
            )

    # Module 7: Violations grouped by category
    grouped_violations: dict[str, list[dict[str, Any]]] = {cat: [] for cat in PRIMARY_VIOLATION_CATEGORIES}
    for case in primary_run.get("cases", []):
        cid = str(case["case_id"])
        diff_cat = diff_by_case[cid]["diff_category"] if cid in diff_by_case else None
        for v in case.get("violations", []):
            if not isinstance(v, Mapping):
                continue
            cat = str(v.get("category", "scheduler_behavior"))
            grouped_violations.setdefault(cat, []).append(
                {
                    "case_id": cid,
                    "case_title": str(case["title"]),
                    "rule_id": str(v.get("rule_id", "")),
                    "category": cat,
                    "severity": str(v.get("severity", "blocking")),
                    "message": str(v.get("message", "")),
                    "event_seq": v.get("event_seq"),
                    "sim_time_s": v.get("sim_time_s"),
                    "operation_id": v.get("operation_id"),
                    "details": dict(v.get("details", {})) if isinstance(v.get("details"), Mapping) else {},
                    "fix": _extract_fix_suggestion(v),
                    "diff_category": diff_cat,
                }
            )

    violation_groups: list[dict[str, Any]] = []
    ordered_v_cats = list(PRIMARY_VIOLATION_CATEGORIES) + [
        c for c in sorted(grouped_violations.keys()) if c not in PRIMARY_VIOLATION_CATEGORIES
    ]
    for cat in ordered_v_cats:
        meta = VIOLATION_CATEGORY_META.get(
            cat,
            {
                "title": cat,
                "code": cat,
                "default_fix": "请结合违规事件上下文与规则契约定位原因并修正。",
            },
        )
        entries = grouped_violations.get(cat, [])
        violation_groups.append(
            {
                "category": cat,
                "title": meta["title"],
                "count": len(entries),
                "blocking_count": sum(1 for e in entries if e["severity"] == "blocking"),
                "inconclusive_count": sum(1 for e in entries if e["severity"] == "inconclusive"),
                "warning_count": sum(1 for e in entries if e["severity"] == "warning"),
                "items": entries,
            }
        )

    # Module 8: Reproducibility metadata
    repro_runs = [
        _build_reproducibility_block(
            primary_meta,
            label="候选版本 (Candidate)" if is_comparison else "本次验证运行 (Run)",
        )
    ]
    if baseline_meta is not None:
        repro_runs.insert(0, _build_reproducibility_block(baseline_meta, label="基线版本 (Baseline)"))

    replay_command = str(payload.get("replay_command") or primary_run.get("replay_command") or "").strip()

    # Module 9: Uncovered capabilities & validation boundaries (strictly from payload)
    boundaries: list[str] = []
    for source_meta in ([primary_meta, baseline_meta] if baseline_meta is not None else [primary_meta]):
        for entry in source_meta.get("uncovered_boundaries", []):
            text = str(entry).strip()
            if text and text not in boundaries:
                boundaries.append(text)

    verdict = str(payload["verdict"])
    exit_code = int(payload["exit_code"])

    return {
        "report_kind": kind,
        "schema_version": str(payload.get("schema_version", VALIDATE_SCHEMA_VERSION)),
        "overview": {
            "verdict": verdict,
            "exit_code": exit_code,
            "suite_id": str(primary_meta["suite_id"]),
            "run_id": str(primary_meta["run_id"]),
            "scheduler_name": str(primary_meta["scheduler_name"]),
            "scheduler_version": str(primary_meta["scheduler_version"]),
            "baseline_scheduler_name": str(baseline_meta["scheduler_name"]) if baseline_meta else None,
            "baseline_scheduler_version": str(baseline_meta["scheduler_version"]) if baseline_meta else None,
            "transport": str(primary_meta["transport"]),
            "adapter_name": str(primary_meta["adapter_name"]),
            "created_utc": str(primary_meta.get("created_utc", "")),
            "sim_evaluation_version": str(primary_meta["sim_evaluation_version"]),
            "source_commit": str(primary_meta["source_commit"]),
            "total_cases": total_cases,
            "passed_cases": passed_cases,
            "failed_cases": failed_cases,
            "inconclusive_cases": inconclusive_cases,
            "pass_rate": pass_rate,
            "total_events": total_events,
            "total_violations": total_violations,
            "fault_triggered_types": fault_triggered_types,
            "fault_total_types": len(ALL_FAULT_TYPES),
            "fault_required_rules_total": fault_required_rules_total,
            "fault_satisfied_rules_total": fault_satisfied_rules_total,
            "fault_missing_types": fault_missing_types,
        },
        "scenarios": {
            "rows": scenario_rows,
            "categories": categories_seen,
            "transports": transports_seen,
            "category_stats": category_stats,
        },
        "fault_coverage": {
            "items": fault_items,
            "triggered_types": fault_triggered_types,
            "total_types": len(ALL_FAULT_TYPES),
            "required_rules_total": fault_required_rules_total,
            "satisfied_rules_total": fault_satisfied_rules_total,
            "missing_types": fault_missing_types,
        },
        "comparison": comparison_block,
        "divergences": divergences,
        "timelines": timelines,
        "timeline_case_order": [row["case_id"] for row in scenario_rows]
        + [cid for cid in timelines if cid not in {row["case_id"] for row in scenario_rows}],
        "violations": {
            "total": total_violations,
            "groups": violation_groups,
        },
        "reproducibility": {
            "runs": repro_runs,
            "primary": repro_runs[-1],
            "replay_command": replay_command,
        },
        "uncovered_boundaries": boundaries,
    }


__all__ = [
    "DIFF_LABELS",
    "FAULT_LABELS",
    "LIFECYCLE_DISPLAY_STAGES",
    "PRIMARY_VIOLATION_CATEGORIES",
    "VALID_EXIT_CODES",
    "VALID_REPORT_KINDS",
    "VALID_VERDICTS",
    "VIOLATION_CATEGORY_META",
    "build_report_view_model",
    "load_report_json",
    "normalize_report_payload",
    "validate_report_payload",
    "write_report_json",
]
