"""Validation tests for LabDojo Validate report schema and standalone HTML renderer."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from labdojo.validate.contract import (
    ALL_FAULT_TYPES,
    DIFF_CATEGORIES,
    EXIT_INCONCLUSIVE,
    EXIT_PASS,
    EXIT_VIOLATION,
    VALIDATE_SCHEMA_VERSION,
    CaseVerdict,
    ComparabilityCheck,
    ComparisonCaseDiff,
    ComparisonReport,
    DivergencePoint,
    FaultTriggerEvidence,
    RuleViolation,
    RunMetadata,
    RunReport,
    ValidationEvent,
)
from labdojo.validate.protocols import HtmlReportRendererProtocol
from labdojo.validate.report_html import (
    HtmlReportRenderer,
    render_report_html,
    write_report_html,
)
from labdojo.validate.report_schema import (
    PRIMARY_VIOLATION_CATEGORIES,
    build_report_view_model,
    load_report_json,
    normalize_report_payload,
    validate_report_payload,
    write_report_json,
)


def _make_metadata(
    *,
    run_id: str = "run-cand-001",
    suite_id: str = "empty_three_device_suite",
    scheduler_name: str = "SynthScheduler",
    scheduler_version: str = "2.1.0",
    transport: str = "http",
    seed: int = 20261226,
    uncovered_boundaries: tuple[str, ...] | None = None,
) -> RunMetadata:
    kwargs: dict = {
        "run_id": run_id,
        "suite_id": suite_id,
        "suite_digest": "a1b2c3d4e5f60718293a4b5c6d7e8f90" * 2,
        "scheduler_name": scheduler_name,
        "scheduler_version": scheduler_version,
        "transport": transport,
        "adapter_name": "synthetic_enterprise",
        "adapter_digest": "f0e1d2c3b4a5968778695a4b3c2d1e0f" * 2,
        "sim_evaluation_version": "sim-eval-2026.12.26",
        "source_commit": "07e335c9deadbeef1234567890abcdef12345678",
        "parameter_snapshot_digest": "11223344556677889900aabbccddeeff" * 2,
        "parameter_snapshot": {"handoff_duration_s": 2.0},
        "seed": seed,
        "created_utc": "2026-12-26T08:30:00Z",
    }
    if uncovered_boundaries is not None:
        kwargs["uncovered_boundaries"] = uncovered_boundaries
    return RunMetadata(**kwargs)


def _make_sample_run_report(
    *,
    run_id: str = "run-cand-001",
    scheduler_version: str = "2.1.0",
    seed: int = 20261226,
    verdict: str = "FAIL",
    exit_code: int = EXIT_VIOLATION,
    case2_verdict: str = "FAIL",
    case2_exit: int = EXIT_VIOLATION,
    replay_command: str = "python -m labdojo.validate run --suite empty_three_device_suite --seed 20261226",
    uncovered_boundaries: tuple[str, ...] | None = None,
) -> RunReport:
    ev_pass_1 = ValidationEvent(
        run_id=run_id,
        case_id="case_nominal_handoff",
        session_id="sess-1",
        event_seq=1,
        sim_time_s=0.0,
        wall_time_s=0.012,
        caller="scheduler",
        transport="python",
        event_type="operation_completed",
        operation="move_carrier",
        operation_id="op-001",
        attempt_id="att-001",
        device_id="shaker_1",
        carrier_id="plate-1",
        accepted=True,
        effective=True,
        delivered=True,
        client_confirmed=True,
        payload={
            "lifecycle": {
                "request_received": True,
                "action_started": True,
                "action_effective": True,
                "action_completed": True,
                "receipt_sent": True,
                "client_confirmed": True,
            }
        },
    )
    ev_fault_1 = ValidationEvent(
        run_id=run_id,
        case_id="case_receipt_loss",
        session_id="sess-2",
        event_seq=1,
        sim_time_s=2.0,
        wall_time_s=0.025,
        caller="scheduler",
        transport="http",
        event_type="fault_injected",
        operation="move_carrier",
        operation_id="op-101",
        attempt_id="att-101",
        device_id="shaker_1",
        carrier_id="plate-1",
        accepted=True,
        effective=True,
        delivered=False,
        client_confirmed=False,
        fault_id="flt-receipt-1",
        fault_type="receipt_lost",
        error_code="RECEIPT_LOST",
    )
    ev_fault_2 = ValidationEvent(
        run_id=run_id,
        case_id="case_receipt_loss",
        session_id="sess-2",
        event_seq=2,
        sim_time_s=2.5,
        wall_time_s=0.031,
        caller="scheduler",
        transport="http",
        event_type="operation_result",
        operation="move_carrier",
        operation_id="op-102",
        attempt_id="att-102",
        device_id="shaker_1",
        carrier_id="plate-1",
        accepted=False,
        effective=False,
        delivered=True,
        client_confirmed=False,
        error_code="COMMAND_REJECTED",
    )

    case1 = CaseVerdict(
        case_id="case_nominal_handoff",
        title="正常交接与工位确认",
        category="nominal",
        transport="python",
        verdict="PASS",
        exit_code=EXIT_PASS,
        required=True,
        seed=seed,
        scenario_digest="sc1-digest",
        sim_time_s=2.0,
        wall_time_ms=15.4,
        event_count=1,
        event_digest="ev1-digest",
        final_carrier_slots={"plate-1": "shaker.nest", "plate-2": "bench.slot_2"},
        fault_evidence=(
            FaultTriggerEvidence(
                fault_id="flt-busy-1",
                fault_type="device_busy",
                required=True,
                triggered_count=1,
                trigger_event_seqs=(1,),
                trigger_sim_times_s=(0.0,),
            ),
        ),
        violations=(),
        events=(ev_pass_1,),
    )
    case2_violations = (
        (
            RuleViolation(
                rule_id="R-SCH-001",
                category="scheduler_behavior",
                severity="blocking",
                message="回执丢失后未查询板位即盲目重发 move_carrier",
                event_seq=2,
                sim_time_s=2.5,
                operation_id="op-102",
                details={"fix": "在 RECEIPT_LOST 后先执行 read_state 核对板位状态"},
            ),
            RuleViolation(
                rule_id="R-COV-002",
                category="coverage_evidence",
                severity="inconclusive",
                message="必测故障 device_offline 未在本次场景触发",
                event_seq=None,
                sim_time_s=None,
                details={},
            ),
        )
        if case2_verdict != "PASS"
        else ()
    )
    case2 = CaseVerdict(
        case_id="case_receipt_loss",
        title="回执丢失后防盲目重试",
        category="fault_recovery",
        transport="http",
        verdict=case2_verdict,
        exit_code=case2_exit,
        required=True,
        seed=seed,
        scenario_digest="sc2-digest",
        sim_time_s=4.5,
        wall_time_ms=42.8,
        event_count=2,
        event_digest="ev2-digest",
        final_carrier_slots={"plate-1": "shaker.nest", "plate-2": "bench.slot_2"},
        fault_evidence=(
            FaultTriggerEvidence(
                fault_id="flt-receipt-1",
                fault_type="receipt_lost",
                required=True,
                triggered_count=1,
                trigger_event_seqs=(1,),
                trigger_sim_times_s=(2.0,),
            ),
            FaultTriggerEvidence(
                fault_id="flt-offline-1",
                fault_type="device_offline",
                required=True,
                triggered_count=0,
            ),
        ),
        violations=case2_violations,
        events=(ev_fault_1, ev_fault_2),
        first_wrong_decision=(
            {
                "step_index": 2,
                "event_seq": 2,
                "sim_time_s": 2.5,
                "rule_id": "R-SCH-001",
                "operation": "move_carrier",
                "reason": "候选调度器在未核对板位前直接重发写指令",
            }
            if case2_verdict != "PASS"
            else None
        ),
    )

    passed = 1 + (1 if case2_verdict == "PASS" else 0)
    failed = 1 if case2_verdict == "FAIL" else 0
    inc = 1 if case2_verdict == "INCONCLUSIVE" else 0
    return RunReport(
        metadata=_make_metadata(
            run_id=run_id,
            scheduler_version=scheduler_version,
            seed=seed,
            uncovered_boundaries=uncovered_boundaries,
        ),
        verdict=verdict,
        exit_code=exit_code,
        total_cases=2,
        passed_cases=passed,
        failed_cases=failed,
        inconclusive_cases=inc,
        expected_case_ids=("case_nominal_handoff", "case_receipt_loss"),
        fault_coverage={
            "device_busy": {"required": 1, "triggered": 1, "satisfied": 1},
            "receipt_lost": {"required": 1, "triggered": 1, "satisfied": 1},
            "device_offline": {"required": 1, "triggered": 0, "satisfied": 0},
        },
        cases=(case1, case2),
        replay_command=replay_command,
    )


def _make_sample_comparison_report(*, comparable: bool = True) -> ComparisonReport:
    baseline = _make_sample_run_report(
        run_id="run-base-000",
        scheduler_version="2.0.0",
        verdict="PASS",
        exit_code=EXIT_PASS,
        case2_verdict="PASS",
        case2_exit=EXIT_PASS,
    )
    candidate = _make_sample_run_report(
        run_id="run-cand-001",
        scheduler_version="2.1.0",
        verdict="FAIL" if comparable else "INCONCLUSIVE",
        exit_code=EXIT_VIOLATION if comparable else EXIT_INCONCLUSIVE,
        case2_verdict="FAIL",
        case2_exit=EXIT_VIOLATION,
    )
    div = DivergencePoint(
        case_id="case_receipt_loss",
        step_index=2,
        sim_time_s=2.5,
        divergence_kind="blind_retry_after_receipt_loss",
        reason="Baseline 先调用 read_state 核实板位，Candidate 直接重发 move_carrier 触发拒绝。",
        baseline_event={
            "event_seq": 2,
            "sim_time_s": 2.4,
            "event_type": "operation_completed",
            "operation": "read_state",
            "device_id": "shaker_1",
            "effective": False,
            "delivered": True,
        },
        candidate_event={
            "event_seq": 2,
            "sim_time_s": 2.5,
            "event_type": "operation_result",
            "operation": "move_carrier",
            "device_id": "shaker_1",
            "carrier_id": "plate-1",
            "error_code": "COMMAND_REJECTED",
            "delivered": True,
        },
    )
    diffs = (
        ComparisonCaseDiff(
            case_id="case_nominal_handoff",
            title="正常交接与工位确认",
            category="nominal",
            transport="python",
            baseline_verdict="PASS",
            candidate_verdict="PASS",
            diff_category="unchanged_pass" if comparable else "incomparable",
            notes="双版本均稳定通过",
        ),
        ComparisonCaseDiff(
            case_id="case_receipt_loss",
            title="回执丢失后防盲目重试",
            category="fault_recovery",
            transport="http",
            baseline_verdict="PASS",
            candidate_verdict="FAIL",
            diff_category="regression" if comparable else "incomparable",
            first_divergence=div,
            baseline_violations=(),
            candidate_violations=candidate.cases[1].violations,
            notes="2.1.0 在回执丢失分支引入盲目重发回归",
        ),
    )
    counts = (
        {
            "regression": 1,
            "existing_issue": 0,
            "fixed": 0,
            "unchanged_pass": 1,
            "incomparable": 0,
        }
        if comparable
        else {
            "regression": 0,
            "existing_issue": 0,
            "fixed": 0,
            "unchanged_pass": 0,
            "incomparable": 2,
        }
    )
    return ComparisonReport(
        baseline=baseline,
        candidate=candidate,
        comparability=ComparabilityCheck(
            comparable=comparable,
            mismatches=() if comparable else ("suite_digest mismatch: baseline vs candidate",),
        ),
        verdict="FAIL" if comparable else "INCONCLUSIVE",
        exit_code=EXIT_VIOLATION if comparable else EXIT_INCONCLUSIVE,
        case_diffs=diffs,
        counts=counts,
        replay_command="python -m labdojo.validate compare --baseline run-base-000.json --candidate run-cand-001.json",
    )


def _extract_inline_scripts(html_doc: str) -> tuple[str, str]:
    data_match = re.search(
        r'<script id="validate-report-data" type="application/json">(.*?)</script>',
        html_doc,
        flags=re.DOTALL,
    )
    if not data_match:
        raise AssertionError("Missing embedded JSON script block")
    app_matches = re.findall(r"<script>(.*?)</script>", html_doc, flags=re.DOTALL)
    if len(app_matches) != 1:
        raise AssertionError(f"Expected exactly 1 inline app script, found {len(app_matches)}")
    return data_match.group(1), app_matches[0]


class ValidateReportSchemaAndHtmlTest(unittest.TestCase):
    def test_renderer_implements_protocol(self) -> None:
        renderer = HtmlReportRenderer()
        self.assertIsInstance(renderer, HtmlReportRendererProtocol)

    def test_schema_normalize_validate_and_json_roundtrip(self) -> None:
        run_report = _make_sample_run_report()
        comp_report = _make_sample_comparison_report()

        run_norm = normalize_report_payload(run_report)
        self.assertEqual(run_norm["report_kind"], "run")
        self.assertEqual(run_norm["schema_version"], VALIDATE_SCHEMA_VERSION)
        self.assertEqual(validate_report_payload(run_norm)["verdict"], "FAIL")

        # Raw dict without explicit report_kind or summary should still normalize cleanly
        raw_run_dict = dict(run_norm)
        raw_run_dict.pop("report_kind")
        raw_run_dict.pop("summary")
        re_norm = normalize_report_payload(raw_run_dict)
        self.assertEqual(re_norm["report_kind"], "run")
        self.assertEqual(re_norm["summary"]["total_cases"], 2)
        self.assertEqual(re_norm["summary"]["passed_cases"], 1)

        comp_norm = normalize_report_payload(comp_report)
        self.assertEqual(comp_norm["report_kind"], "comparison")
        self.assertEqual(comp_norm["counts"]["regression"], 1)

        with tempfile.TemporaryDirectory() as tmp:
            run_json = Path(tmp) / "nested" / "run_report.json"
            comp_json = Path(tmp) / "nested" / "comp_report.json"
            write_report_json(run_report, run_json)
            write_report_json(comp_report, comp_json)
            self.assertEqual(load_report_json(run_json)["metadata"]["run_id"], "run-cand-001")
            self.assertEqual(load_report_json(comp_json)["counts"]["unchanged_pass"], 1)

    def test_schema_rejects_invalid_payloads(self) -> None:
        with self.assertRaises(ValueError):
            validate_report_payload({})
        with self.assertRaises(ValueError):
            validate_report_payload({"report_kind": "unknown", "verdict": "PASS", "exit_code": 0})
        bad_run = normalize_report_payload(_make_sample_run_report())
        bad_run["exit_code"] = 99
        with self.assertRaises(ValueError):
            validate_report_payload(bad_run)
        bad_nan = normalize_report_payload(_make_sample_run_report())
        bad_nan["cases"][0]["sim_time_s"] = float("nan")
        with self.assertRaises(ValueError):
            normalize_report_payload(bad_nan)
        with self.assertRaises(TypeError):
            normalize_report_payload("not-a-report")  # type: ignore[arg-type]

    def test_schema_rejects_malformed_run_summary_counts(self) -> None:
        fields = ("total_cases", "passed_cases", "failed_cases", "inconclusive_cases")
        for field in fields:
            for invalid in (True, False, 1.9, -0.5, "2", -1, None):
                with self.subTest(field=field, invalid=invalid):
                    raw = _make_sample_run_report().to_dict()
                    raw["summary"][field] = invalid
                    # Check with and without the optional derived pass rate.
                    for include_rate in (True, False):
                        with self.subTest(include_rate=include_rate):
                            if not include_rate:
                                raw["summary"].pop("pass_rate", None)
                            with self.assertRaisesRegex(ValueError, rf"summary\.{field}"):
                                validate_report_payload(raw)

        for invalid in (None, [], "summary"):
            with self.subTest(summary=invalid):
                raw = _make_sample_run_report().to_dict()
                raw["summary"] = invalid
                with self.assertRaisesRegex(ValueError, "summary must be a mapping"):
                    validate_report_payload(raw)

        for side in ("baseline", "candidate"):
            with self.subTest(side=side):
                raw = _make_sample_comparison_report().to_dict()
                raw[side]["summary"]["failed_cases"] = -0.5
                with self.assertRaisesRegex(ValueError, r"summary\.failed_cases"):
                    normalize_report_payload(raw)

    def test_summary_pass_rate_is_bounded_and_consistent(self) -> None:
        for rate in (True, False, "0.5", [], {}, -0.1, 1.75, 10**400, 0.75):
            with self.subTest(rate=rate):
                raw = _make_sample_run_report().to_dict()
                raw["summary"]["pass_rate"] = rate
                with self.assertRaisesRegex(ValueError, r"summary\.pass_rate"):
                    validate_report_payload(raw)

        for side in ("baseline", "candidate"):
            with self.subTest(side=side):
                raw = _make_sample_comparison_report().to_dict()
                raw[side]["summary"]["pass_rate"] = 1.75
                with self.assertRaisesRegex(ValueError, r"summary\.pass_rate"):
                    normalize_report_payload(raw)

    def test_summary_outcomes_cannot_exceed_total(self) -> None:
        for counts in (
            {"total_cases": 0, "passed_cases": 1},
            {"total_cases": 2, "passed_cases": 3},
            {"total_cases": 2, "failed_cases": 10**400},
            {"total_cases": 2, "inconclusive_cases": 10**400},
            {"total_cases": 2, "passed_cases": 1, "failed_cases": 1, "inconclusive_cases": 1},
        ):
            with self.subTest(counts=counts):
                raw = _make_sample_run_report().to_dict()
                raw["summary"] = counts
                with self.assertRaisesRegex(ValueError, r"cannot exceed summary\.total_cases"):
                    validate_report_payload(raw)

    def test_summary_pass_rate_defaults_and_boundaries(self) -> None:
        raw = _make_sample_run_report().to_dict()
        raw["summary"].pop("pass_rate")
        self.assertEqual(validate_report_payload(raw)["summary"]["pass_rate"], 0.5)
        raw["summary"]["pass_rate"] = None
        self.assertEqual(validate_report_payload(raw)["summary"]["pass_rate"], 0.5)
        raw["summary"] = {"passed_cases": 1}
        self.assertEqual(validate_report_payload(raw)["summary"]["pass_rate"], 0.5)
        for total, passed, rate in ((0, 0, 0), (2, 0, 0), (2, 2, 1)):
            with self.subTest(total=total, passed=passed):
                raw["summary"] = {
                    "total_cases": total, "passed_cases": passed,
                    "failed_cases": total - passed, "pass_rate": rate,
                }
                self.assertEqual(normalize_report_payload(raw)["summary"]["pass_rate"], rate)

    def test_report_cli_rejects_malformed_summary_without_writing_html(self) -> None:
        raw = _make_sample_run_report().to_dict()
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "run.json"
            html_path = Path(tmp) / "report.html"
            command = [
                sys.executable, "-m", "labdojo", "validate", "report",
                "--input", str(source), "--html", str(html_path), "--json-stdout",
            ]
            source.write_text(json.dumps(raw), encoding="utf-8")
            good = subprocess.run(command, capture_output=True, text=True, check=False)
            self.assertEqual(good.returncode, EXIT_PASS, good.stderr)
            self.assertTrue(html_path.is_file())
            html_path.unlink()

            for field, value in (("failed_cases", -0.5), ("pass_rate", 1.75)):
                with self.subTest(field=field):
                    invalid = _make_sample_run_report().to_dict()
                    invalid["summary"][field] = value
                    source.write_text(json.dumps(invalid), encoding="utf-8")
                    bad = subprocess.run(command, capture_output=True, text=True, check=False)
                    self.assertEqual(bad.returncode, EXIT_INCONCLUSIVE, bad.stderr)
                    self.assertIn(f"summary.{field}", bad.stderr)
                    self.assertFalse(html_path.exists())

    def test_view_model_lifecycle_and_all_8_faults(self) -> None:
        vm = build_report_view_model(_make_sample_run_report())
        fault_types = [item["fault_type"] for item in vm["fault_coverage"]["items"]]
        for ft in ALL_FAULT_TYPES:
            self.assertIn(ft, fault_types)
        by_ft = {item["fault_type"]: item for item in vm["fault_coverage"]["items"]}
        self.assertEqual(by_ft["device_busy"]["status"], "satisfied")
        self.assertEqual(by_ft["receipt_lost"]["status"], "satisfied")
        self.assertEqual(by_ft["device_offline"]["status"], "missing")
        self.assertEqual(by_ft["response_delay"]["status"], "untriggered")

        # Verify 6-stage lifecycle derivation for receipt_lost event (effective=True, delivered=False)
        receipt_ev = vm["timelines"]["case_receipt_loss"]["events"][0]
        self.assertTrue(receipt_ev["lifecycle"]["request_received"])
        self.assertTrue(receipt_ev["lifecycle"]["action_effective"])
        self.assertFalse(receipt_ev["lifecycle"]["receipt_sent"])
        self.assertFalse(receipt_ev["lifecycle"]["client_confirmed"])
        self.assertTrue(receipt_ev["is_fault"])

    def test_render_all_9_modules_for_run_and_comparison(self) -> None:
        for label, report_obj in (
            ("run_dataclass", _make_sample_run_report()),
            ("run_dict", _make_sample_run_report().to_dict()),
            ("comparison_dataclass", _make_sample_comparison_report(comparable=True)),
            ("comparison_incomparable", _make_sample_comparison_report(comparable=False)),
        ):
            with self.subTest(kind=label):
                html_doc = render_report_html(report_obj)
                self.assertIn("<!doctype html>", html_doc.lower())
                for module_name in (
                    "overview",
                    "scenarios",
                    "faults",
                    "comparison",
                    "divergence",
                    "timeline",
                    "violations",
                    "reproducibility",
                    "boundaries",
                ):
                    self.assertIn(f'data-module="{module_name}"', html_doc)

                # Inline SVG charts in scenarios
                self.assertIn('class="donut-svg"', html_doc)
                self.assertIn('class="bars-svg"', html_doc)
                # All 8 fault types rendered
                for ft in ALL_FAULT_TYPES:
                    self.assertIn(f'data-fault-type="{ft}"', html_doc)
                # All 5 diff categories rendered
                for dc in DIFF_CATEGORIES:
                    self.assertIn(f'data-diff-category="{dc}"', html_doc)
                # All 4 primary violation categories rendered
                for vc in PRIMARY_VIOLATION_CATEGORIES:
                    self.assertIn(f'data-violation-category="{vc}"', html_doc)
                # 6 lifecycle stage tokens rendered
                for tok in ("received", "started", "effective", "completed", "receipt_sent", "confirmed"):
                    self.assertIn(f">{tok}</span>", html_doc)
                # Reproducibility fields and copy button
                for field_name in (
                    "run_id",
                    "suite_digest",
                    "seed",
                    "sim_evaluation_version",
                    "source_commit",
                    "parameter_snapshot_digest",
                    "adapter_digest",
                ):
                    self.assertIn(f"<dt>{field_name}</dt>", html_doc)
                self.assertIn('id="copy-replay-btn"', html_doc)

    def test_zero_hardcoded_data_dynamic_rendering(self) -> None:
        report_a = _make_sample_run_report(
            run_id="run-alpha-111",
            scheduler_version="1.0.0-alpha",
            seed=11111,
            verdict="PASS",
            exit_code=EXIT_PASS,
            case2_verdict="PASS",
            case2_exit=EXIT_PASS,
            replay_command="labdojo-validate replay --id alpha-111",
            uncovered_boundaries=("Custom Alpha Boundary Only",),
        )
        report_b = _make_sample_run_report(
            run_id="run-beta-999",
            scheduler_version="9.9.9-beta",
            seed=99999,
            verdict="INCONCLUSIVE",
            exit_code=EXIT_INCONCLUSIVE,
            case2_verdict="INCONCLUSIVE",
            case2_exit=EXIT_INCONCLUSIVE,
            replay_command="labdojo-validate replay --id beta-999",
            uncovered_boundaries=(),
        )
        html_a = render_report_html(report_a)
        html_b = render_report_html(report_b)

        self.assertIn("run-alpha-111", html_a)
        self.assertNotIn("run-beta-999", html_a)
        self.assertIn("100.0%", html_a)
        self.assertIn('data-exit-code="0"', html_a)
        self.assertIn("Custom Alpha Boundary Only", html_a)
        self.assertIn("labdojo-validate replay --id alpha-111", html_a)

        self.assertIn("run-beta-999", html_b)
        self.assertNotIn("run-alpha-111", html_b)
        self.assertIn("50.0%", html_b)
        self.assertIn('data-exit-code="2"', html_b)
        self.assertNotIn("Custom Alpha Boundary Only", html_b)
        self.assertIn("labdojo-validate replay --id beta-999", html_b)

    def test_xss_and_script_breakout_escaping(self) -> None:
        evil = '</script><script>window.__xss=1</script><img src=x onerror="alert(1)">'
        base_dict = _make_sample_comparison_report().to_dict()
        base_dict["candidate"]["metadata"]["scheduler_name"] = f"Sched {evil}"
        base_dict["candidate"]["metadata"]["uncovered_boundaries"] = [f"Boundary {evil}"]
        base_dict["candidate"]["cases"][1]["title"] = f"Title {evil}"
        base_dict["candidate"]["cases"][1]["violations"][0]["message"] = f"Violation {evil}"
        base_dict["case_diffs"][1]["first_divergence"]["reason"] = f"Reason {evil}"
        base_dict["replay_command"] = f"echo {evil}"

        html_doc = render_report_html(base_dict)

        # Raw breakout tags must never appear
        self.assertNotIn("</script><script>", html_doc)
        self.assertNotIn('<img src=x onerror="alert(1)">', html_doc)
        self.assertEqual(html_doc.count("<script"), 2)
        self.assertEqual(html_doc.count("</script>"), 2)

        # Embedded JSON must remain valid JSON and preserve original string after parse
        json_text, _ = _extract_inline_scripts(html_doc)
        self.assertNotIn("</script>", json_text)
        parsed = json.loads(json_text)
        self.assertEqual(parsed["overview"]["scheduler_name"], f"Sched {evil}")
        self.assertEqual(parsed["uncovered_boundaries"][0], f"Boundary {evil}")

    def test_brand_compliance_offline_only_and_no_dashes(self) -> None:
        comp_html = render_report_html(_make_sample_comparison_report())
        run_html = render_report_html(_make_sample_run_report())

        for doc in (run_html, comp_html):
            # Brand mark and colors
            self.assertIn("Lab<strong>Dojo</strong><em>Validate</em>", doc)
            self.assertIn('"Gill Sans","Helvetica Neue",sans-serif', doc)
            for token in (
                "#3558a9",
                "#234b96",
                "#16253b",
                "#586981",
                "#dce4f0",
                "#f3f6fa",
                "#107568",
                "#e0f1eb",
                "#ac4319",
                "#ffebdf",
                "#9a5b00",
                "#fff4d6",
                "border-radius:15px",
            ):
                self.assertIn(token, doc)

            # Font weight strictly <= 700 (forbid 800, 900, bolder)
            self.assertIsNone(
                re.search(r"font-weight\s*:\s*(8\d\d|9\d\d|bolder)\b", doc, flags=re.IGNORECASE)
            )
            self.assertIsNone(
                re.search(r'font-weight="(8\d\d|9\d\d|bolder)"', doc, flags=re.IGNORECASE)
            )

            # Zero external resources
            self.assertNotIn("http://", doc)
            self.assertNotIn("https://", doc)
            self.assertIsNone(re.search(r"<script[^>]+src=", doc, flags=re.IGNORECASE))
            self.assertIsNone(re.search(r'<link[^>]+rel=["\']stylesheet["\']', doc, flags=re.IGNORECASE))

            # Zero em-dash or en-dash
            self.assertNotIn("\u2014", doc)
            self.assertNotIn("\u2013", doc)

            # Responsive breakpoints and overflow guards for 1440px / 760px / 390px
            self.assertIn("@media (max-width:900px)", doc)
            self.assertIn("@media (max-width:600px)", doc)
            self.assertIn(".table-wrap{width:100%;overflow-x:auto", doc)

        # Also check zero em/en dash in owned Python source files
        repo_root = Path(__file__).resolve().parents[2]
        for rel in (
            "labdojo/validate/report_schema.py",
            "labdojo/validate/report_html.py",
            "labdojo/tests/validate_validate_report.py",
        ):
            src = (repo_root / rel).read_text(encoding="utf-8")
            self.assertNotIn("\u2014", src, f"em-dash found in {rel}")
            self.assertNotIn("\u2013", src, f"en-dash found in {rel}")

    def test_write_report_html_and_inline_js_syntax(self) -> None:
        comp_report = _make_sample_comparison_report()
        with tempfile.TemporaryDirectory() as tmp:
            out_path = write_report_html(comp_report, Path(tmp) / "out" / "report.html")
            self.assertTrue(out_path.exists())
            content = out_path.read_text(encoding="utf-8")

        json_text, app_js = _extract_inline_scripts(content)
        parsed = json.loads(json_text)
        self.assertEqual(parsed["report_kind"], "comparison")

        # The standard library check pins the syntax-tested application on
        # hosts without Node. Also parse the actual script when available.
        self.assertEqual(sha256(app_js.encode()).hexdigest(),
                         "59930fc22a53e6ad8c9759219196df9d086082a807fd004abe6cb3bc3c81aa57")
        node_bin = shutil.which("node")
        if node_bin is None:
            return
        proc = subprocess.run(
            [node_bin, "-e", "new Function(process.argv[1]);", app_js],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Inline JS syntax error:\n{proc.stderr}")


if __name__ == "__main__":
    unittest.main()
