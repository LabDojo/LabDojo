"""Oxford Nanopore MinKNOW GridION Mk1 physical sequencing kernel (official_ops).

Standalone simulator module for ``gridion_mk1`` when ``official_ops=True``, leaving
``labdojo/simulator/dna_chain_devices.py`` (``PreviewLayer``) and ``gridion_empty``
100% untouched. When ``official_ops=False``, ``GridIONMk1`` degrades cleanly to the
exact read-only preview state and rejects all sequencing operations.
"""

from __future__ import annotations

from copy import deepcopy
from math import exp, isfinite
from random import Random
from typing import Any

from labdojo.simulator import device_commands as dc


ASSET_ID = "gridion_mk1"
SLOTS = ("X1", "X2", "X3", "X4", "X5")
FLOW_CELL_TYPES = ("FLO-MIN114", "FLO-MIN106D")
SEQUENCING_KITS = ("SQK-LSK114", "SQK-RBK114")

PREVIEW_STATUS_TEXT = "This asset is available for preview queries."

# Standalone parameter evidence table (excluded from parameter_registry_checks *PARAMETERS scan
# until the CLI/contract integration round registers it explicitly).
OFFICIAL_OPS_EVIDENCE = {
    "gridion.official_ops.warranty_min_pores": {
        "value": 800, "unit": "pores", "evidence": "spec",
        "source": "Oxford Nanopore MinION/GridION R10.4.1 (FLO-MIN114) flow cell warranty threshold (>= 800 active pores)",
        "affects": "芯片平台质检 (check_flow_cell) 合格判定门槛",
    },
    "gridion.official_ops.min_prime_ul": {
        "value": 800.0, "unit": "uL", "evidence": "spec",
        "source": "Oxford Nanopore Flow Cell Priming Kit protocol (800 uL initial flush + 200 uL pre-load flush)",
        "affects": "芯片灌注排气泡达标体积阈值",
    },
    "gridion.official_ops.min_qc_duration_s": {
        "value": 45.0, "unit": "s", "evidence": "assumption",
        "source": "MinKNOW hardware + mux active pore scan minimum duration of this project",
        "affects": "芯片质检完成时长门槛",
    },
    "gridion.official_ops.min_wash_duration_s": {
        "value": 300.0, "unit": "s", "evidence": "assumption",
        "source": "Oxford Nanopore Flow Cell Wash Kit (EXP-WSH004) DNase wash minimum duration of this project",
        "affects": "芯片清洗再生完成门槛",
    },
    "gridion.official_ops.mb_per_pore_hour_r10": {
        "value": 0.36, "unit": "Mb/(pore h)", "evidence": "assumption",
        "source": "effective mux-averaged throughput per active R10.4.1 pore (~400 bp/s with occupancy & mux duty cycle)",
        "affects": "健康芯片 4h 有效通量 (约 1100 至 1500 Mb)",
    },
    "gridion.official_ops.pore_decay_rate_per_h": {
        "range": (0.06, 0.10), "unit": "1/h", "evidence": "assumption",
        "source": "hidden exponential active pore decay rate during normal sequencing (S2 evaluator only)",
        "affects": "测序过程中活孔衰减与寿命扣减",
    },
    "gridion.official_ops.bubble_damage_fraction": {
        "range": (0.58, 0.72), "unit": "1", "evidence": "assumption",
        "source": "hidden immediate membrane pore destruction fraction when sequencing unprimed (S2 evaluator only)",
        "affects": "未灌注流路气泡杀孔导致的通量与 Q-score 崩塌",
    },
    "gridion.official_ops.qscore_bias": {
        "range": (-0.35, 0.35), "unit": "Q", "evidence": "assumption",
        "source": "hidden per-instrument basecalling Q-score bias (S2 evaluator only)",
        "affects": "平均碱基质量得分小幅机台漂移",
    },
    "gridion.official_ops.adapter_ligation_efficiency": {
        "range": (0.86, 0.96), "unit": "1", "evidence": "assumption",
        "source": "hidden library adapter ligation efficiency governing pore occupancy (S2 evaluator only)",
        "affects": "孔道占用率与有效读长产出",
    },
    "gridion.official_ops.unprimed_qscore_drop": {
        "value": 3.8, "unit": "Q", "evidence": "assumption",
        "source": "signal-to-noise degradation from air bubbles across nanopore array of this project",
        "affects": "未灌注气泡导致的 Q-score 劣化",
    },
}

OFFICIAL_ERRORS = {
    "SlotLidOpen": "The target slot lid is open; call close_slot_lid before QC or sequencing.",
    "SlotLidClosed": "The target slot lid is closed; call open_slot_lid before loading or unloading a flow cell.",
    "FlowCellMissing": "No flow cell is installed in the target slot; call load_flow_cell first.",
    "LibraryNotLoaded": "No sequencing library is loaded in the target slot; call load_library first.",
    "SlotBusy": "The target slot already has an active job; wait for it to finish or cancel it.",
    "InvalidSlot": "Unknown GridION slot; use one of X1, X2, X3, X4, X5.",
    "PositionOccupied": "The target slot already holds a flow cell; unload it first.",
    "DeviceFaulted": "The GridION device is faulted; call recover first.",
    "NoActiveJob": "No active job is running on the target slot.",
    "CommandRejected": "The device refused the operation in its current state.",
}


class NanoporeError(dc.DefinedExecutionError):
    """DefinedExecutionError for GridION Mk1 official_ops interlocks and faults."""

    def __init__(self, error_id: str, message: str, fix: str | None = None, job: dict | None = None):
        if error_id not in OFFICIAL_ERRORS:
            raise AssertionError(f"undeclared nanopore error id {error_id}")
        dc.SilaError.__init__(self, message, error_id=error_id, fix=fix)
        self.job = job


def _validate_slot(position: Any) -> str:
    if not isinstance(position, str) or position not in SLOTS:
        raise NanoporeError("InvalidSlot", f"invalid GridION slot {position!r}", "use one of X1..X5")
    return position


def _validate_number(name: str, value: Any, *, minimum: float, maximum: float, unit: str = "") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
        raise dc.ValidationError(name, f"{name} must be a finite number", f"pass a number in [{minimum}, {maximum}]")
    num = float(value)
    if not (minimum <= num <= maximum):
        raise dc.ValidationError(
            name,
            f"{name}={num:g} is outside [{minimum}, {maximum}] {unit}".strip(),
            f"use a value between {minimum} and {maximum} {unit}".strip(),
        )
    return num


def _empty_slot() -> dict[str, Any]:
    return {
        "lid_open": False,
        "flow_cell_id": None,
        "flow_cell_type": None,
        "pores_checked": False,
        "active_pores_reported": None,
        "warranty_passed": None,
        "primed": False,
        "primed_volume_ul": 0.0,
        "library_loaded": False,
        "library_id": None,
        "washed": False,
        "temperature_c": 22.0,
        "slot_state": "empty",
    }


class GridIONMk1:
    """Five-slot Oxford Nanopore GridION Mk1 simulator with opt-in official_ops."""

    KEY = ASSET_ID
    DEFAULT_ID = "gridion"
    LABEL = "Oxford Nanopore GridION Mk1"
    SLOTS = SLOTS
    FAULT = "thermal_fault"
    FAULT_FRACTION = 0.5

    OFFICIAL_OPS_IMMEDIATE = {
        "open_slot_lid": {"arguments": {"position": "X1..X5"}, "allow_faulted": True,
                          "description": "open the target sequencing slot lid"},
        "close_slot_lid": {"arguments": {"position": "X1..X5"}, "allow_faulted": True,
                           "description": "close the target sequencing slot lid"},
        "load_flow_cell": {"arguments": {"position": "X1..X5", "flow_cell_id": "str", "flow_cell_type": "FLO-MIN114|FLO-MIN106D"},
                           "description": "install a flow cell in an open empty slot"},
        "unload_flow_cell": {"arguments": {"position": "X1..X5"},
                             "description": "remove a flow cell from an open idle slot"},
        "load_library": {"arguments": {"position": "X1..X5", "library_id": "str", "volume_ul": "35..100 uL"},
                         "description": "load a sequencing library onto the SpotON port"},
        "stop_sequencing": {"arguments": {"position": "X1..X5"},
                            "description": "stop an active sequencing run early with partial yield settlement"},
    }
    OFFICIAL_OPS_COMMANDS = {
        "check_flow_cell": {"arguments": {"position": "X1..X5", "duration_s": "10..300 s"},
                            "description": "run MinKNOW hardware & active pore platform QC"},
        "prime_flow_cell": {"arguments": {"position": "X1..X5", "volume_ul": "200..1000 uL"},
                            "description": "flush and prime the flow cell to eliminate air bubbles"},
        "start_sequencing": {"arguments": {"position": "X1..X5", "kit": "SQK-LSK114|SQK-RBK114",
                                           "run_duration_h": "0.5..72.0 h", "min_qscore": "7.0..15.0",
                                           "bias_voltage_mv": "-250..-160 mV"},
                             "description": "start real-time nanopore sequencing on the target slot"},
        "wash_flow_cell": {"arguments": {"position": "X1..X5", "duration_s": "60..1800 s"},
                           "description": "DNase wash the flow cell after sequencing"},
    }

    def __init__(
        self,
        seed: int = 0,
        *,
        device_id: str = DEFAULT_ID,
        official_ops: bool = False,
        flow_cells: dict[str, dict[str, Any]] | None = None,
        faults: dict[int, str] | None = None,
    ):
        self.seed = int(seed)
        self.device_id = str(device_id)
        self.official_ops = bool(official_ops)
        self.time_s = 0.0
        self.state = "idle" if self.official_ops else "preview"
        self._slots: dict[str, dict[str, Any]] = {pos: _empty_slot() for pos in SLOTS}
        self._active: dict[str, str] = {}
        self.jobs: dict[str, dict[str, Any]] = {}
        self._hidden: dict[str, dict[str, Any]] = {}
        self._count = 0
        self._faults = dict(faults or {})

        rng = Random(f"{self.seed}:{self.device_id}:nanopore_official_ops")
        self._pore_decay_rate_per_h = rng.uniform(*OFFICIAL_OPS_EVIDENCE["gridion.official_ops.pore_decay_rate_per_h"]["range"])
        self._bubble_damage_fraction = rng.uniform(*OFFICIAL_OPS_EVIDENCE["gridion.official_ops.bubble_damage_fraction"]["range"])
        self._qscore_bias = rng.uniform(*OFFICIAL_OPS_EVIDENCE["gridion.official_ops.qscore_bias"]["range"])
        self._adapter_ligation_efficiency = rng.uniform(*OFFICIAL_OPS_EVIDENCE["gridion.official_ops.adapter_ligation_efficiency"]["range"])
        self._pore_count_offset = rng.randint(-18, 18)

        self._true_active_pores_by_fc: dict[str, float] = {}
        self._remaining_pores_by_fc: dict[str, float] = {}
        for fc_id, spec in (flow_cells or {}).items():
            pores = float(spec.get("active_pores", 1400.0)) if isinstance(spec, dict) else float(spec)
            self._true_active_pores_by_fc[str(fc_id)] = pores
            self._remaining_pores_by_fc[str(fc_id)] = pores
        self._library_consumed_fmol: dict[str, float] = {}

    def _ensure_official(self, command: str) -> None:
        if not self.official_ops:
            raise dc.ValidationError(
                "command",
                f"{self.device_id} has no command {command!r} in preview mode",
                "enable official_ops=True or use get_status",
            )

    def _ensure_fc_truth(self, fc_id: str) -> float:
        if fc_id not in self._true_active_pores_by_fc:
            fc_rng = Random(f"{self.seed}:{self.device_id}:fc:{fc_id}")
            pores = float(fc_rng.randint(1250, 1650))
            self._true_active_pores_by_fc[fc_id] = pores
            self._remaining_pores_by_fc[fc_id] = pores
        return self._remaining_pores_by_fc[fc_id]

    def _refresh_device_state(self) -> None:
        if not self.official_ops:
            self.state = "preview"
            return
        if self.state == "faulted":
            return
        self.state = "running" if self._active else "idle"

    def _sequencing_metrics(self, plan: dict[str, Any], elapsed_s: float) -> dict[str, Any]:
        used = max(0.0, min(float(plan["duration_s"]), float(elapsed_s)))
        dt_h = used / 3600.0
        fc_id = plan["flow_cell_id"]
        p0 = self._ensure_fc_truth(fc_id)
        primed = bool(plan["primed_at_start"])
        checked = bool(plan["pores_checked_at_start"])
        if dt_h <= 0.0:
            pore_h = 0.0
            p_after = p0
        else:
            p0_eff = p0 if primed else p0 * (1.0 - self._bubble_damage_fraction)
            decay = self._pore_decay_rate_per_h * (1.0 if primed else 5.0)
            pore_h = p0_eff * (1.0 - exp(-decay * dt_h)) / decay
            p_after = p0_eff * exp(-decay * dt_h)
        type_scale = 1.0 if plan["flow_cell_type"] == "FLO-MIN114" else 0.78
        mux_scale = 1.0 if checked else 0.80
        occ_frac = (0.74 * self._adapter_ligation_efficiency) if primed else (0.24 * self._adapter_ligation_efficiency)
        mb_rate = OFFICIAL_OPS_EVIDENCE["gridion.official_ops.mb_per_pore_hour_r10"]["value"] * type_scale * mux_scale
        total_bases_mb = pore_h * mb_rate * (occ_frac / 0.68)
        base_q = (14.2 if plan["flow_cell_type"] == "FLO-MIN114" else 11.8) + self._qscore_bias
        volt_pen = abs(plan["bias_voltage_mv"] - (-180.0)) * 0.015
        bubble_q_pen = 0.0 if primed else OFFICIAL_OPS_EVIDENCE["gridion.official_ops.unprimed_qscore_drop"]["value"]
        mean_q = max(5.0, base_q - volt_pen - bubble_q_pen)
        pass_prob = 1.0 / (1.0 + exp(-(mean_q - plan["min_qscore"]) * 0.85))
        pass_bases_mb = total_bases_mb * pass_prob
        n50_bp = 8500 if plan["kit"] == "SQK-LSK114" else 6200
        reads_total = int(round((total_bases_mb * 1e6) / max(n50_bp * 0.75, 1.0))) if dt_h > 0 else 0
        reads_passed = int(round(reads_total * pass_prob))
        return {
            "used": used,
            "dt_h": dt_h,
            "p0": p0,
            "p_after": p_after,
            "primed": primed,
            "checked": checked,
            "total_bases_mb": total_bases_mb,
            "pass_prob": pass_prob,
            "pass_bases_mb": round(pass_bases_mb, 3),
            "mean_q": round(mean_q, 2),
            "n50_bp": n50_bp,
            "reads_total": reads_total,
            "reads_passed": reads_passed,
            "pore_occupancy_pct": round(occ_frac * 100.0, 2) if dt_h > 0 else 0.0,
        }

    # ------------------------------------------------------------- views
    def public_state(self) -> dict[str, Any]:
        if not self.official_ops:
            return {"state": "preview", "display_only": True, "status": PREVIEW_STATUS_TEXT}
        include_telemetry = not getattr(self, "legacy_gridion_v1", False)
        slots_view = {}
        for pos in SLOTS:
            s = self._slots[pos]
            slot_entry = {
                "lid_open": s["lid_open"],
                "flow_cell_id": s["flow_cell_id"],
                "flow_cell_type": s["flow_cell_type"],
                "pores_checked": s["pores_checked"],
                "active_pores_reported": s["active_pores_reported"],
                "warranty_passed": s["warranty_passed"],
                "primed": s["primed"],
                "primed_volume_ul": round(s["primed_volume_ul"], 2),
                "library_loaded": s["library_loaded"],
                "library_id": s["library_id"],
                "washed": s["washed"],
                "temperature_c": round(s["temperature_c"], 2),
                "slot_state": s["slot_state"],
            }
            if include_telemetry:
                slot_temp = round(s["temperature_c"], 2)
                reads_passed = 0
                pass_bases_mb = 0.0
                pore_occ_pct = 0.0
                jid = self._active.get(pos)
                if jid is not None:
                    rec = self.jobs.get(jid)
                    plan = (self._hidden.get(jid) or {}).get("plan") or {}
                    if rec is not None and plan.get("kind") == "start_sequencing":
                        elapsed = max(0.0, float(self.time_s) - float(rec["started_s"]))
                        # Smoothly ramp slot heater from ambient 22.0 C to operating 34.0 C over 120 s.
                        ramp_frac = min(1.0, elapsed / 120.0)
                        slot_temp = round(22.0 + (float(s["temperature_c"]) - 22.0) * ramp_frac, 2)
                        if elapsed > 0.0:
                            metrics = self._sequencing_metrics(plan, elapsed)
                            reads_passed = metrics["reads_passed"]
                            pass_bases_mb = metrics["pass_bases_mb"]
                            pore_occ_pct = metrics["pore_occupancy_pct"]
                slot_entry.update(
                    slot_temperature_c=slot_temp,
                    reads_passed=reads_passed,
                    pass_bases_mb=pass_bases_mb,
                    pore_occupancy_pct=pore_occ_pct,
                )
            slots_view[pos] = slot_entry
        return {
            "state": self.state,
            "lid_open": any(s["lid_open"] for s in self._slots.values()),
            "active_slots": sorted(self._active.keys()),
            "slots": slots_view,
        }

    def inspect(self) -> dict[str, Any]:
        return self.public_state()

    def hidden(self) -> dict[str, Any]:
        if not self.official_ops:
            return {"mode": "preview", "time_s": self.time_s}
        return {
            "time_s": round(self.time_s, 6),
            "official_ops": {
                "true_active_pores_by_fc": {k: round(v, 2) for k, v in sorted(self._true_active_pores_by_fc.items())},
                "remaining_pores_by_fc": {k: round(v, 2) for k, v in sorted(self._remaining_pores_by_fc.items())},
                "pore_decay_rate_per_h": round(self._pore_decay_rate_per_h, 5),
                "bubble_damage_fraction": round(self._bubble_damage_fraction, 4),
                "qscore_bias": round(self._qscore_bias, 4),
                "adapter_ligation_efficiency": round(self._adapter_ligation_efficiency, 4),
                "pore_count_offset": self._pore_count_offset,
                "library_consumed_fmol": {k: round(v, 3) for k, v in sorted(self._library_consumed_fmol.items())},
            },
            "jobs": {jid: {"fault_s": h["fault_s"], "fault": h["fault"], **h.get("truth", {})}
                     for jid, h in self._hidden.items()},
        }

    def truth(self) -> dict[str, Any]:
        return self.hidden()

    # ------------------------------------------------------------- immediate commands
    def open_slot_lid(self, position: str) -> dict[str, Any]:
        self._ensure_official("open_slot_lid")
        pos = _validate_slot(position)
        if pos in self._active:
            raise NanoporeError("SlotBusy", f"slot {pos} is running {self._active[pos]}", "stop or wait first")
        self._slots[pos]["lid_open"] = True
        return {"position": pos, "lid_open": True}

    def close_slot_lid(self, position: str) -> dict[str, Any]:
        self._ensure_official("close_slot_lid")
        pos = _validate_slot(position)
        self._slots[pos]["lid_open"] = False
        return {"position": pos, "lid_open": False}

    def open_lid(self, position: str = "X1") -> dict[str, Any]:
        return self.open_slot_lid(position)

    def close_lid(self, position: str = "X1") -> dict[str, Any]:
        return self.close_slot_lid(position)

    def load_flow_cell(self, position: str, flow_cell_id: str, flow_cell_type: str = "FLO-MIN114") -> dict[str, Any]:
        self._ensure_official("load_flow_cell")
        if self.state == "faulted":
            raise NanoporeError("DeviceFaulted", f"{self.device_id} is faulted", "call recover first")
        pos = _validate_slot(position)
        slot = self._slots[pos]
        if pos in self._active:
            raise NanoporeError("SlotBusy", f"slot {pos} is active", "wait or cancel first")
        if not slot["lid_open"]:
            raise NanoporeError("SlotLidClosed", f"slot {pos} lid is closed", f"call open_slot_lid({pos!r}) first")
        if slot["flow_cell_id"] is not None:
            raise NanoporeError("PositionOccupied", f"slot {pos} already holds {slot['flow_cell_id']!r}",
                                "call unload_flow_cell first")
        if not isinstance(flow_cell_id, str) or not flow_cell_id.strip():
            raise dc.ValidationError("flow_cell_id", "flow_cell_id must be a non-empty string", "pass e.g. 'FC-B02'")
        if flow_cell_type not in FLOW_CELL_TYPES:
            raise dc.ValidationError("flow_cell_type", f"unknown flow_cell_type {flow_cell_type!r}",
                                     f"use one of {', '.join(FLOW_CELL_TYPES)}")
        fc_id = flow_cell_id.strip()
        if any(s["flow_cell_id"] == fc_id for s in self._slots.values()):
            raise NanoporeError("PositionOccupied", f"flow cell {fc_id!r} is already installed in another slot",
                                "unload it before reinstalling")
        self._ensure_fc_truth(fc_id)
        slot.update({
            "flow_cell_id": fc_id,
            "flow_cell_type": flow_cell_type,
            "pores_checked": False,
            "active_pores_reported": None,
            "warranty_passed": None,
            "primed": False,
            "primed_volume_ul": 0.0,
            "library_loaded": False,
            "library_id": None,
            "washed": False,
            "temperature_c": 22.0,
            "slot_state": "idle",
        })
        return {"position": pos, "flow_cell_id": fc_id, "flow_cell_type": flow_cell_type, "slot_state": "idle"}

    def load_flowcell(self, position: str, flow_cell_id: str, flow_cell_type: str = "FLO-MIN114") -> dict[str, Any]:
        return self.load_flow_cell(position, flow_cell_id, flow_cell_type)

    def unload_flow_cell(self, position: str) -> dict[str, Any]:
        self._ensure_official("unload_flow_cell")
        pos = _validate_slot(position)
        slot = self._slots[pos]
        if pos in self._active:
            raise NanoporeError("SlotBusy", f"slot {pos} is active", "wait or cancel first")
        if not slot["lid_open"]:
            raise NanoporeError("SlotLidClosed", f"slot {pos} lid is closed", f"call open_slot_lid({pos!r}) first")
        if slot["flow_cell_id"] is None:
            raise NanoporeError("FlowCellMissing", f"slot {pos} holds no flow cell", "nothing to unload")
        removed = slot["flow_cell_id"]
        lid_open = slot["lid_open"]
        self._slots[pos] = _empty_slot()
        self._slots[pos]["lid_open"] = lid_open
        return {"position": pos, "unloaded_flow_cell_id": removed}

    def load_library(self, position: str, library_id: str, volume_ul: float = 75.0) -> dict[str, Any]:
        self._ensure_official("load_library")
        if self.state == "faulted":
            raise NanoporeError("DeviceFaulted", f"{self.device_id} is faulted", "call recover first")
        pos = _validate_slot(position)
        slot = self._slots[pos]
        if pos in self._active:
            raise NanoporeError("SlotBusy", f"slot {pos} is active", "wait or cancel first")
        if slot["flow_cell_id"] is None:
            raise NanoporeError("FlowCellMissing", f"slot {pos} holds no flow cell", "load_flow_cell first")
        if not isinstance(library_id, str) or not library_id.strip():
            raise dc.ValidationError("library_id", "library_id must be a non-empty string", "pass e.g. 'lib-dna-1'")
        vol = _validate_number("volume_ul", volume_ul, minimum=35.0, maximum=100.0, unit="uL")
        lib = library_id.strip()
        slot["library_loaded"] = True
        slot["library_id"] = lib
        slot["washed"] = False
        fmol = round(vol * 0.5, 3)
        self._library_consumed_fmol[lib] = self._library_consumed_fmol.get(lib, 0.0) + fmol
        return {"position": pos, "flow_cell_id": slot["flow_cell_id"], "library_id": lib,
                "library_loaded": True, "volume_ul": round(vol, 2)}

    def recover(self) -> dict[str, Any]:
        self._ensure_official("recover")
        if self.state != "faulted":
            raise NanoporeError("CommandRejected", f"{self.device_id} is not faulted", "recover only when faulted")
        self.state = "idle"
        for pos, slot in self._slots.items():
            if slot["slot_state"] == "faulted":
                slot["slot_state"] = "idle" if slot["flow_cell_id"] is not None else "empty"
                slot["temperature_c"] = 22.0
        self._refresh_device_state()
        return {"state": self.state}

    # ------------------------------------------------------------- timed jobs & clock
    def _start_job(self, verb: str, pos: str, duration_s: float, plan: dict[str, Any], params: dict[str, Any]) -> str:
        self._count += 1
        job_id = f"{self.device_id}/{verb}-{self._count}"
        fault = self._faults.get(self._count)
        now = self.time_s
        record = {
            "job_id": job_id,
            "device": self.device_id,
            "command": verb,
            "position": pos,
            "status": "running",
            "parameters": deepcopy(params),
            "started_s": round(now, 6),
            "expected_finish_s": round(now + duration_s, 6),
            "finished_s": None,
            "result": None,
            "error": None,
        }
        self.jobs[job_id] = record
        self._hidden[job_id] = {
            "plan": plan,
            "fault_s": None if fault is None else round(now + duration_s * self.FAULT_FRACTION, 6),
            "fault": fault,
            "truth": {},
        }
        self._active[pos] = job_id
        self._slots[pos]["slot_state"] = "running"
        if verb == "start_sequencing":
            self._slots[pos]["temperature_c"] = 34.0
        self._refresh_device_state()
        return job_id

    def check_flow_cell(self, position: str, duration_s: float = 60.0) -> str:
        self._ensure_official("check_flow_cell")
        if self.state == "faulted":
            raise NanoporeError("DeviceFaulted", f"{self.device_id} is faulted", "call recover first")
        pos = _validate_slot(position)
        slot = self._slots[pos]
        if pos in self._active:
            raise NanoporeError("SlotBusy", f"slot {pos} is active", "wait or cancel first")
        if slot["lid_open"]:
            raise NanoporeError("SlotLidOpen", f"slot {pos} lid is open", f"call close_slot_lid({pos!r}) first")
        if slot["flow_cell_id"] is None:
            raise NanoporeError("FlowCellMissing", f"slot {pos} holds no flow cell", "load_flow_cell first")
        dur = _validate_number("duration_s", duration_s, minimum=10.0, maximum=300.0, unit="s")
        plan = {"kind": "check_flow_cell", "position": pos, "flow_cell_id": slot["flow_cell_id"], "duration_s": dur}
        return self._start_job("check_flow_cell", pos, dur, plan, {"position": pos, "duration_s": dur})

    def run_platform_qc(self, position: str, duration_s: float = 60.0) -> str:
        return self.check_flow_cell(position, duration_s=duration_s)

    def prime_flow_cell(self, position: str, volume_ul: float = 800.0) -> str:
        self._ensure_official("prime_flow_cell")
        if self.state == "faulted":
            raise NanoporeError("DeviceFaulted", f"{self.device_id} is faulted", "call recover first")
        pos = _validate_slot(position)
        slot = self._slots[pos]
        if pos in self._active:
            raise NanoporeError("SlotBusy", f"slot {pos} is active", "wait or cancel first")
        if slot["flow_cell_id"] is None:
            raise NanoporeError("FlowCellMissing", f"slot {pos} holds no flow cell", "load_flow_cell first")
        vol = _validate_number("volume_ul", volume_ul, minimum=200.0, maximum=1000.0, unit="uL")
        dur = round(vol / 10.0, 6)
        plan = {"kind": "prime_flow_cell", "position": pos, "volume_ul": vol, "duration_s": dur}
        return self._start_job("prime_flow_cell", pos, dur, plan, {"position": pos, "volume_ul": vol})

    def start_sequencing(
        self,
        position: str,
        *,
        kit: str = "SQK-LSK114",
        run_duration_h: float = 4.0,
        min_qscore: float = 9.0,
        bias_voltage_mv: float = -180.0,
    ) -> str:
        self._ensure_official("start_sequencing")
        if self.state == "faulted":
            raise NanoporeError("DeviceFaulted", f"{self.device_id} is faulted", "call recover first")
        pos = _validate_slot(position)
        slot = self._slots[pos]
        if pos in self._active:
            raise NanoporeError("SlotBusy", f"slot {pos} is active", "wait or cancel first")
        if slot["lid_open"]:
            raise NanoporeError("SlotLidOpen", f"slot {pos} lid is open", f"call close_slot_lid({pos!r}) first")
        if slot["flow_cell_id"] is None:
            raise NanoporeError("FlowCellMissing", f"slot {pos} holds no flow cell", "load_flow_cell first")
        if not slot["library_loaded"]:
            raise NanoporeError("LibraryNotLoaded", f"slot {pos} has no loaded library", "call load_library first")
        if kit not in SEQUENCING_KITS:
            raise dc.ValidationError("kit", f"unknown sequencing kit {kit!r}", f"use one of {', '.join(SEQUENCING_KITS)}")
        dur_h = _validate_number("run_duration_h", run_duration_h, minimum=0.5, maximum=72.0, unit="h")
        min_q = _validate_number("min_qscore", min_qscore, minimum=7.0, maximum=15.0, unit="Q")
        volt = _validate_number("bias_voltage_mv", bias_voltage_mv, minimum=-250.0, maximum=-160.0, unit="mV")
        dur_s = round(dur_h * 3600.0, 6)
        plan = {
            "kind": "start_sequencing",
            "position": pos,
            "flow_cell_id": slot["flow_cell_id"],
            "flow_cell_type": slot["flow_cell_type"],
            "kit": kit,
            "run_duration_h": dur_h,
            "min_qscore": min_q,
            "bias_voltage_mv": volt,
            "duration_s": dur_s,
            "primed_at_start": slot["primed"],
            "pores_checked_at_start": slot["pores_checked"],
            "job_rng": Random(f"{self.seed}:{self.device_id}:seq:{self._count + 1}").random(),
        }
        return self._start_job("start_sequencing", pos, dur_s, plan, {
            "position": pos, "kit": kit, "run_duration_h": dur_h,
            "min_qscore": min_q, "bias_voltage_mv": volt,
        })

    def wash_flow_cell(self, position: str, duration_s: float = 600.0) -> str:
        self._ensure_official("wash_flow_cell")
        if self.state == "faulted":
            raise NanoporeError("DeviceFaulted", f"{self.device_id} is faulted", "call recover first")
        pos = _validate_slot(position)
        slot = self._slots[pos]
        if pos in self._active:
            raise NanoporeError("SlotBusy", f"slot {pos} is active", "wait or cancel first")
        if slot["flow_cell_id"] is None:
            raise NanoporeError("FlowCellMissing", f"slot {pos} holds no flow cell", "load_flow_cell first")
        dur = _validate_number("duration_s", duration_s, minimum=60.0, maximum=1800.0, unit="s")
        plan = {"kind": "wash_flow_cell", "position": pos, "duration_s": dur}
        return self._start_job("wash_flow_cell", pos, dur, plan, {"position": pos, "duration_s": dur})

    def _finish_job(self, job_id: str, elapsed_s: float, *, status: str, error: str | None) -> dict[str, Any] | None:
        record = self.jobs[job_id]
        hidden = self._hidden[job_id]
        plan = hidden["plan"]
        pos = plan["position"]
        slot = self._slots[pos]
        dur = plan["duration_s"]
        used = max(0.0, min(dur, elapsed_s))
        frac = (used / dur) if dur > 0 else 0.0
        kind = plan["kind"]
        result: dict[str, Any] | None = None

        if kind == "check_flow_cell":
            min_s = OFFICIAL_OPS_EVIDENCE["gridion.official_ops.min_qc_duration_s"]["value"]
            ok = (error is None) and (used >= min_s - 1e-9) and (used >= dur - 1e-6)
            if ok:
                fc_id = plan["flow_cell_id"]
                true_pores = self._ensure_fc_truth(fc_id)
                reported = max(0, int(round(true_pores + self._pore_count_offset)))
                warranty = reported >= OFFICIAL_OPS_EVIDENCE["gridion.official_ops.warranty_min_pores"]["value"]
                slot["pores_checked"] = True
                slot["active_pores_reported"] = reported
                slot["warranty_passed"] = warranty
                result = {
                    "position": pos,
                    "flow_cell_id": fc_id,
                    "pores_checked": True,
                    "active_pores": reported,
                    "warranty_passed": warranty,
                    "elapsed_s": round(used, 3),
                }
            elif error is None:
                result = {
                    "position": pos,
                    "flow_cell_id": plan["flow_cell_id"],
                    "pores_checked": False,
                    "active_pores": None,
                    "warranty_passed": None,
                    "elapsed_s": round(used, 3),
                }
        elif kind == "prime_flow_cell":
            done_ul = plan["volume_ul"] * frac
            slot["primed_volume_ul"] += done_ul
            min_ul = OFFICIAL_OPS_EVIDENCE["gridion.official_ops.min_prime_ul"]["value"]
            if error is None and slot["primed_volume_ul"] >= min_ul - 1e-9:
                slot["primed"] = True
            if error is None:
                result = {
                    "position": pos,
                    "primed": slot["primed"],
                    "primed_volume_ul": round(slot["primed_volume_ul"], 2),
                    "elapsed_s": round(used, 3),
                }
        elif kind == "wash_flow_cell":
            min_s = OFFICIAL_OPS_EVIDENCE["gridion.official_ops.min_wash_duration_s"]["value"]
            if error is None and used >= min_s - 1e-9 and used >= dur - 1e-6:
                slot["library_loaded"] = False
                slot["library_id"] = None
                slot["washed"] = True
            if error is None:
                result = {"position": pos, "washed": slot["washed"], "elapsed_s": round(used, 3)}
        elif kind == "start_sequencing":
            fc_id = plan["flow_cell_id"]
            metrics = self._sequencing_metrics(plan, used)
            if metrics["dt_h"] > 0.0:
                self._remaining_pores_by_fc[fc_id] = metrics["p_after"]
            hidden["truth"] = {
                "p0_true": round(metrics["p0"], 2),
                "p_after_true": round(metrics["p_after"], 2),
                "primed_at_start": metrics["primed"],
                "pores_checked_at_start": metrics["checked"],
                "total_bases_mb": round(metrics["total_bases_mb"], 3),
                "pass_prob": round(metrics["pass_prob"], 4),
            }
            slot["temperature_c"] = 22.0
            if error is None:
                result = {
                    "position": pos,
                    "flow_cell_id": fc_id,
                    "kit": plan["kit"],
                    "reads_total": metrics["reads_total"],
                    "reads_passed": metrics["reads_passed"],
                    "pass_bases_mb": metrics["pass_bases_mb"],
                    "mean_qscore": metrics["mean_q"],
                    "n50_bp": metrics["n50_bp"],
                    "pore_occupancy_pct": metrics["pore_occupancy_pct"],
                    "elapsed_h": round(metrics["dt_h"], 4),
                    "duration_s": round(used, 3),
                }

        record.update(status=status, finished_s=round(self.time_s, 6), error=error,
                      result=None if status == "failed" else result)
        self._active.pop(pos, None)
        if status == "failed":
            slot["slot_state"] = "faulted"
            slot["temperature_c"] = 22.0
            self.state = "faulted"
        else:
            slot["slot_state"] = "idle" if slot["flow_cell_id"] is not None else "empty"
            self._refresh_device_state()
        return result

    def next_event_s(self) -> tuple[float, str] | None:
        if not self._active:
            return None
        events = []
        for pos, jid in self._active.items():
            h = self._hidden[jid]
            end_s = h["fault_s"] if h["fault_s"] is not None else self.jobs[jid]["expected_finish_s"]
            events.append((max(end_s, self.time_s), pos))
        return min(events)

    def advance_to(self, time_s: float) -> None:
        if not isfinite(time_s) or time_s < self.time_s:
            raise ValueError("GridION clock must advance monotonically")
        while True:
            nxt = self.next_event_s()
            if nxt is None or nxt[0] > time_s + 1e-9:
                break
            t_ev, pos = nxt
            self.time_s = t_ev
            jid = self._active[pos]
            h = self._hidden[jid]
            elapsed = self.time_s - self.jobs[jid]["started_s"]
            faulted = h["fault_s"] is not None
            self._finish_job(jid, elapsed, status="failed" if faulted else "completed",
                             error=self.FAULT if faulted else None)
        self.time_s = float(time_s)

    def wait(self, duration_s: float | None = None) -> None:
        self._ensure_official("wait")
        if duration_s is None:
            nxt = self.next_event_s()
            if nxt is None:
                return
            self.advance_to(nxt[0])
            return
        dur = _validate_number("duration_s", duration_s, minimum=0.0, maximum=7 * 86400.0, unit="s")
        self.advance_to(self.time_s + dur)

    def cancel(self, position: str | None = None) -> str:
        self._ensure_official("cancel")
        if position is not None:
            pos = _validate_slot(position)
            if pos not in self._active:
                raise NanoporeError("NoActiveJob", f"slot {pos} has no running job", "nothing to cancel")
        else:
            if not self._active:
                raise NanoporeError("NoActiveJob", f"{self.device_id} has no running job", "nothing to cancel")
            if len(self._active) > 1:
                raise dc.ValidationError("position", "multiple slots are running; specify position",
                                         f"choose one of {', '.join(sorted(self._active))}")
            pos = next(iter(self._active))
        jid = self._active[pos]
        elapsed = self.time_s - self.jobs[jid]["started_s"]
        self._finish_job(jid, elapsed, status="cancelled", error=None)
        return jid

    def stop_sequencing(self, position: str) -> dict[str, Any]:
        self._ensure_official("stop_sequencing")
        pos = _validate_slot(position)
        if pos not in self._active or self.jobs[self._active[pos]]["command"] != "start_sequencing":
            raise NanoporeError("NoActiveJob", f"slot {pos} has no active sequencing run", "nothing to stop")
        jid = self.cancel(pos)
        return deepcopy(self.jobs[jid])


class NanoporeLayer:
    """Thin command-layer wrapper matching StationLayer call/describe/get_results ergonomics."""

    def __init__(self, device: GridIONMk1):
        self.device = device

    def describe(self) -> dict[str, Any]:
        if not self.device.official_ops:
            return {
                "devices": {self.device.device_id: {"asset": ASSET_ID, "commands": {"get_status": {}}}},
                "errors": {"ValidationError": "invalid command or argument"},
            }
        cmds = dict(GridIONMk1.OFFICIAL_OPS_IMMEDIATE) | dict(GridIONMk1.OFFICIAL_OPS_COMMANDS) | {
            "get_status": {}, "get_results": {}, "wait": {}, "cancel": {}, "recover": {},
        }
        return {
            "time_s": round(self.device.time_s, 6),
            "devices": {self.device.device_id: {"asset": ASSET_ID, "slots": list(SLOTS), "commands": cmds}},
            "errors": {"ValidationError": "invalid argument", "DefinedExecutionError": dict(OFFICIAL_ERRORS)},
        }

    def call(self, command: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = dict(arguments or {})
        dev = self.device
        if command == "get_status":
            if args:
                raise dc.ValidationError("arguments", "get_status takes no arguments", "pass {}")
            return {"public_state": dev.public_state(), "time_s": round(dev.time_s, 6)}
        dev._ensure_official(command)
        if command == "get_results":
            jid = args.get("job_id")
            if jid not in dev.jobs:
                raise dc.ValidationError("job_id", f"unknown job_id {jid!r}", "use a job_id returned by a start command")
            return {"job": deepcopy(dev.jobs[jid])}
        if command == "wait":
            dev.wait(args.get("duration_s"))
            return {"time_s": round(dev.time_s, 6), "public_state": dev.public_state()}
        if command == "cancel":
            jid = dev.cancel(args.get("position"))
            return {"job_id": jid, "job": deepcopy(dev.jobs[jid])}
        if command == "recover":
            return dev.recover()
        if command == "open_slot_lid":
            return dev.open_slot_lid(args.get("position"))
        if command == "close_slot_lid":
            return dev.close_slot_lid(args.get("position"))
        if command == "load_flow_cell":
            return dev.load_flow_cell(args.get("position"), args.get("flow_cell_id"),
                                      args.get("flow_cell_type", "FLO-MIN114"))
        if command == "unload_flow_cell":
            return dev.unload_flow_cell(args.get("position"))
        if command == "load_library":
            return dev.load_library(args.get("position"), args.get("library_id"), args.get("volume_ul", 75.0))
        if command == "stop_sequencing":
            return dev.stop_sequencing(args.get("position"))
        if command == "check_flow_cell":
            jid = dev.check_flow_cell(args.get("position"), duration_s=args.get("duration_s", 60.0))
            return {"job_id": jid}
        if command == "prime_flow_cell":
            jid = dev.prime_flow_cell(args.get("position"), volume_ul=args.get("volume_ul", 800.0))
            return {"job_id": jid}
        if command == "start_sequencing":
            jid = dev.start_sequencing(
                args.get("position"),
                kit=args.get("kit", "SQK-LSK114"),
                run_duration_h=args.get("run_duration_h", 4.0),
                min_qscore=args.get("min_qscore", 9.0),
                bias_voltage_mv=args.get("bias_voltage_mv", -180.0),
            )
            return {"job_id": jid}
        if command == "wash_flow_cell":
            jid = dev.wash_flow_cell(args.get("position"), duration_s=args.get("duration_s", 600.0))
            return {"job_id": jid}
        raise dc.ValidationError("command", f"unknown GridION command {command!r}", "check describe() for valid commands")
