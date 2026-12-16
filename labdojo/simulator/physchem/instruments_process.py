"""Batch 4 physchem stations: BUCHI Lyovapor L-250 Pro, BINDER KBF 115, and Cytiva NanoAssemblr Ignite."""

from dataclasses import replace
from math import exp, log
from random import Random

from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator import device_commands as dc
from labdojo.simulator import lineage
from labdojo.simulator import sample_clock
from labdojo.simulator import sample_state
from labdojo.simulator.physchem.constants import (
    CARGO, CARGO_IN, ETHANOL, EXCIPIENT, ICE, LIPID, MATERIALS,
    MKT_DH_J_MOL, R_GAS, StationError, WATER, _register, lineage_label,
)
from labdojo.simulator.physchem.thermodynamics import (
    _with, equilibrium_water, heat, ice_vapour_pressure_pa, saturation_pressure_pa,
)
from labdojo.simulator.physchem.runtime import CONTAINER_FORMATS, SEALING_AIR, Station, _s, spec


# ================================================================ CHEM-025 BUCHI Lyovapor L-250 Pro

LYO_SOURCE = ("BUCHI Lyovapor L-250 operation manual OM 11594477 version D (7.2.6 steps: step phase, term, shelf "
              "temperature, pressure zone regulated or minimum, pressure; maximum heating rate 3 °C/min; 7.2.7 phases: "
              "temperature action, safety temperature; 7.4 pressure difference test)")
LYO_TDS = ("BUCHI technical data sheet TDS 11594484 Lyovapor L-250 Pro: control range vacuum 0.1 to 1 mbar, lowest "
           "system vacuum 0.03 mbar, shelf heating max. 60 °C, condenser -85 °C, condenser capacity 5 kg, 4 kg/24 h")
LYO_HEAT = _register("buchi_lyo.vial_heat_transfer", value={"kc_w_m2k": 12.0, "kp_w_m2k_pa": 0.8, "kd_per_pa": 0.05},
                     unit="W/(m² K), W/(m² K Pa), 1/Pa", evidence="assumption",
                     source="vial heat transfer Kv = KC + KP P / (1 + KD P) (Pikal, Roy and Shah, J. Pharm. Sci. 73 "
                            "(1984) 1224-1237); values of a generic tubing vial on a heated shelf",
                     affects="一次干燥产品温度和升华速率；压力越高传热越快")
LYO_RESISTANCE = _register("buchi_lyo.cake_resistance", value={"r0": 4.8e4, "a1": 4.8e7, "a2": 50.0},
                           unit="m/s, 1/s, 1/m", evidence="assumption",
                           source="dried-layer resistance Rp = R0 + A1 l / (1 + A2 l) (Pikal, J. Parenter. Sci. Technol. "
                                  "39 (1985) 115-139); synthetic values for excipient M",
                           affects="升华阻力随干层增厚，产品温度升高")
LYO_DESORPTION = _register("buchi_lyo.desorption", value={"k_ref_per_s": 2.8e-4, "ea_kj": 40.0, "t_ref_c": 25.0,
                                                         "collapse_factor": 0.8},
                           unit="1/s, kJ/mol, °C, 1", evidence="assumption",
                           source="first-order secondary drying towards the sorption equilibrium; a collapsed cake "
                                  "desorbs more slowly (lower specific surface); synthetic values",
                           affects="二次干燥残余水分；塌陷后残余水分偏高")
LYO_PIRANI = _register("buchi_lyo.pirani_water_factor", value=1.6, unit="1", evidence="spec",
                       source="Pirani gauges read about 1.6 times the capacitance manometer in water vapour (Patel, "
                              "Doen and Pikal, AAPS PharmSciTech 11 (2010) 73-84)",
                       affects="压差检测判断一次干燥终点")
DH_SUBLIMATION = 2.84e6
VIAL_AREAS_M2 = {"product": 3.8e-4, "vial": 4.9e-4}
_register("buchi_lyo.vial_area_m2", value=VIAL_AREAS_M2, unit="m²", evidence="assumption",
          source="10R tubing vial: inner and outer cross sections", affects="冰层厚度与传热面积")
LYO_CONDENSER_MIN_C = _register("buchi_lyo.condenser_min_temp_c", value=-85.0, unit="°C", evidence="spec",
                                source=LYO_TDS, affects="冷阱预冷最低目标温度")
LYO_CONDENSER_READY_C = _register("buchi_lyo.condenser_ready_temp_c", value=-70.0, unit="°C", evidence="assumption",
                                  source=LYO_TDS + "; readiness threshold for the -85 °C condenser before evacuation",
                                  affects="未达标前拒绝启动冻干方法")
LYO_PRE_COOL_RATE_C_MIN = _register("buchi_lyo.pre_cool_rate_c_per_min", value=3.5, unit="°C/min", evidence="assumption",
                                    source=LYO_SOURCE + " (conditioning phase; ~30 min from ambient to -85 °C assumed)",
                                    affects="冷阱预冷耗时")
LYO_LEAK_TEST_S = _register("buchi_lyo.leak_test_duration_s", value=300.0, unit="s", evidence="assumption",
                            source=LYO_SOURCE + " (servicing vacuum leak test duration)",
                            affects="腔体检漏耗时")
LYO_LEAK_LIMIT_MBAR_MIN = _register("buchi_lyo.leak_rate_limit_mbar_per_min", value=0.05, unit="mbar/min",
                                    evidence="assumption",
                                    source="BUCHI Lyovapor servicing leak test pass criterion (pressure rise limit)",
                                    affects="检漏合格判定阈值")
LYO_NOMINAL_LEAK_MBAR_MIN = _register("buchi_lyo.nominal_leak_rate_mbar_per_min", value=0.008, unit="mbar/min",
                                      evidence="assumption",
                                      source="synthetic tight-seal chamber pressure rise rate during leak test",
                                      affects="正常密封腔体的检漏压升率")
LYO_AERATE_S = _register("buchi_lyo.aerate_duration_s", value=60.0, unit="s", evidence="assumption",
                         source=LYO_SOURCE + " (aerate / vent chamber to atmospheric pressure; duration assumed)",
                         affects="放气破真空耗时")
LYO_DEFROST_THRESHOLD_MG = _register("buchi_lyo.defrost_ice_threshold_mg", value=4_000_000.0, unit="mg",
                                     evidence="assumption",
                                     source=f"{LYO_TDS}: condenser capacity <= 5 kg (<= 4 kg/24 h ice load); synthetic preventive defrost trigger threshold below 5 kg manual capacity",
                                     affects="累计积冰达阈值后须除霜才可再次启动")
LYO_DOOR_ACTUATION_S = _register("buchi_lyo.door_actuation_s", value=5.0, unit="s", evidence="assumption",
                                 source="synthetic chamber door open/close actuation time",
                                 affects="舱门开关耗时")


class FreezeDryer(Station):
    KEY = "buchi_lyo"
    DEFAULT_ID = "lyo"
    CHEM_ID = "CHEM-025"
    LABEL = "BUCHI Lyovapor L-250 Pro freeze dryer with heatable shelves"
    POSITIONS = tuple(range(1, 41))
    FORMATS = ("lyo_vial",)
    CANCEL = True
    FIDELITY = {"note": "预冻在外部冷冻柜完成（手册 3.1.1），本机运行一次干燥和二次干燥方法步骤。产品温度按传热传质稳态求解，塌陷、残余水分与 Pirani 读数为仿真假设；4 层搁板共 40 个瓶位为示意。",
                "source": "https://www.buchi.com/en/products/instruments/lyovapor-l-250"}
    STEP = {
        "phase": _s("string", "step phase", enum=["primary", "secondary"], evidence="spec", source=LYO_SOURCE,
                    affects="步骤属于一次或二次干燥"),
        "term": _s("number", "duration of the step", unit="min", minimum=1.0, maximum=10080.0, evidence="assumption",
                   source=LYO_SOURCE + " (range of this project)", affects="步骤时长"),
        "shelf_temperature": _s("number", "shelf temperature setpoint", unit="°C", minimum=-60.0, maximum=60.0,
                                evidence="spec", source=LYO_TDS + "; lower limit in the simulation (213.15 K)",
                                affects="一次干燥产品温度、二次干燥速率"),
        "pressure_zone": _s("string", "regulated (pressure setpoint) or minimum (maximum vacuum)",
                            enum=["regulated", "minimum"], required=False, default="regulated", evidence="spec",
                            source=LYO_SOURCE, affects="腔体压力"),
        "pressure": _s("number", "regulated chamber pressure", unit="mbar", minimum=0.1, maximum=1.0, required=False,
                       default=0.2, evidence="spec", source=LYO_TDS, affects="腔体压力：升华推动力与传热"),
    }
    SETTINGS = {
        "steps": _s("records", "method steps in order (up to 30)", fields=STEP, min_items=1, max_items=30,
                    default=[{"phase": "primary", "term": 1200.0, "shelf_temperature": -10.0, "pressure_zone": "regulated",
                              "pressure": 0.2},
                             {"phase": "secondary", "term": 360.0, "shelf_temperature": 30.0, "pressure_zone": "regulated",
                              "pressure": 0.2}], evidence="spec", source=LYO_SOURCE, affects="冻干方法"),
        "collapse_temperature": _s("number", "set collapse temperature of the product (sample protection)", unit="°C",
                                   minimum=-80.0, maximum=0.0, default=-30.0, evidence="assumption",
                                   source=LYO_SOURCE + " (range of this project)", affects="样品保护阈值"),
        "temperature_action": _s("string", "primary drying: action when the product sensor exceeds the collapse "
                                 "temperature minus the safety temperature", enum=["none", "sample_protection", "message"],
                                 default="none", evidence="spec", source=LYO_SOURCE,
                                 affects="sample_protection 暂停搁板加热"),
        "safety_temperature": _s("number", "margin below the set collapse temperature", unit="K", minimum=0.0,
                                 maximum=20.0, default=2.0, evidence="assumption", source=LYO_SOURCE + " (range of this project)",
                                 affects="样品保护触发点"),
        "product_sensor": _s("integer", "shelf position of the vial with the product temperature sensor", minimum=1,
                             maximum=40, default=1, evidence="assumption",
                             source="optional product temperature sensor (manual 7.4.4); position numbering of this project",
                             affects="哪只瓶的产品温度被记录和用于样品保护"),
        "pressure_difference_test": _s("boolean", "end primary drying by the pressure difference test",
                                       enum=[True, False], default=False, evidence="spec", source=LYO_SOURCE,
                                       affects="一次干燥是否按压差提前结束"),
        "pdt_limit": _s("number", "pressure difference limit (Pirani minus capacitive)", unit="mbar", minimum=0.001,
                        maximum=0.5, default=0.01, evidence="assumption", source=LYO_SOURCE + " (range of this project)",
                        affects="终点判断"),
        "pdt_term": _s("number", "time the difference must stay below the limit", unit="min", minimum=1.0,
                       maximum=600.0, default=30.0, evidence="assumption", source=LYO_SOURCE + " (range of this project)",
                       affects="终点判断"),
    }
    COMMANDS = {"start_method": {"arguments": {}, "description": "evacuate the chamber and run the method steps on "
                                               "all loaded pre-frozen vials"}}
    OFFICIAL_OPS_IMMEDIATE = {
        "open_door": {"arguments": {}, "allow_faulted": True,
                      "description": "open the freeze dryer chamber door (requires atmospheric pressure)"},
        "close_door": {"arguments": {}, "allow_faulted": True,
                       "description": "close and seal the freeze dryer chamber door"},
    }
    OFFICIAL_OPS_COMMANDS = {
        "pre_cool": {
            "arguments": {
                "target_temp_c": _s("number", "condenser pre-cool target temperature", unit="°C",
                                    minimum=-85.0, maximum=0.0, default=-85.0, required=False,
                                    evidence="spec", source=LYO_TDS, affects="冷阱预冷目标温度，最低 -85 °C"),
            },
            "description": "pre-cool the ice condenser to target_temp_c before freeze drying",
        },
        "leak_test": {
            "arguments": {},
            "description": "evacuate the closed chamber and measure the vacuum pressure rise rate",
        },
        "aerate": {
            "arguments": {
                "gas": _s("string", "venting gas used to break chamber vacuum",
                          enum=["air", "nitrogen"], default="air", required=False,
                          evidence="spec",
                          source=LYO_SOURCE + " (aerate chamber with ambient air or inert nitrogen)",
                          affects="放气回压气体"),
            },
            "description": "vent the chamber back to atmospheric pressure with air or nitrogen",
        },
        "defrost": {
            "arguments": {},
            "description": "hot-gas defrost accumulated ice from the ice condenser",
        },
    }
    RESULTS = {
        "log": "process values every 5 min",
        "log[].time_min": "time since the method start (min)",
        "log[].step": "running step number",
        "log[].phase": "primary or secondary",
        "log[].shelf_temperature_c": "shelf temperature (°C)",
        "log[].product_temperature_c": "product sensor temperature (°C)",
        "log[].condenser_temperature_c": "ice condenser temperature (°C)",
        "log[].pressure_capacitive_mbar": "chamber pressure, capacitance gauge (mbar)",
        "log[].pressure_pirani_mbar": "chamber pressure, Pirani gauge (mbar; reads high in water vapour)",
        "events": "step changes, sample protection and endpoint events",
        "events[].time_min": "time of the event (min)",
        "events[].event": "step_started, sample_protection_on, sample_protection_off, pressure_difference_passed or method_end",
        "events[].step": "step number of the event",
        "primary_drying_end_min": "time the pressure difference test ended primary drying (min; null otherwise)",
    }
    MANUAL = {
        "purpose": "Freeze drying of pre-frozen vials: sublimation of ice (primary drying) and desorption of the "
                   "remaining water (secondary drying) on heatable shelves.",
        "principle": "Under vacuum the ice sublimes; shelf heat supplies the sublimation enthalpy and the product "
                     "settles at a temperature where heat input and vapour flow balance. Higher shelf temperature and "
                     "pressure warm the product; above the collapse temperature the dried cake collapses and keeps more "
                     "water after secondary drying. The Pirani gauge reads high while water vapour dominates; its "
                     "approach to the capacitance gauge marks the end of sublimation (pressure difference test). The "
                     "instrument does not measure residual moisture; use Karl Fischer on the dried cakes.",
        "operation": "Freeze the vials in an external freezer, load them on the shelves, set the steps, the sample "
                     "protection and the optional pressure difference test, then start_method. Vials stay on the "
                     "shelves after the method.",
        "preconditions": ["all loaded vials frozen (no liquid)", "at least one primary step",
                          "total ice below the 5 kg condenser capacity"],
    }

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        self._door_open = False
        self._under_vacuum = False
        self._chamber_pressure_mbar = 1013.25
        self._atmosphere_gas = "air"
        self._condenser_temp_c = 22.0
        self._accumulated_ice_mg = 0.0
        self._last_leak_rate_mbar_min = None

    def open_door(self):
        return self.execute_immediate("open_door", {})

    def close_door(self):
        return self.execute_immediate("close_door", {})

    def extra_state(self):
        if not self.official_ops:
            return {}
        return {
            "door_open": self._door_open,
            "under_vacuum": self._under_vacuum,
            "chamber_pressure_mbar": round(self._chamber_pressure_mbar, 4),
            "atmosphere_gas": self._atmosphere_gas,
            "condenser_temperature_c": round(self._condenser_temp_c, 2),
            "pre_cooled": self._condenser_temp_c <= LYO_CONDENSER_READY_C + 1e-9,
            "accumulated_ice_mg": round(self._accumulated_ice_mg, 3),
            "defrost_required": self._accumulated_ice_mg >= LYO_DEFROST_THRESHOLD_MG - 1e-9,
            "last_leak_rate_mbar_min": self._last_leak_rate_mbar_min,
        }

    def accept(self, position, container):
        if self.official_ops and not self._door_open:
            raise StationError("DoorClosed", f"{self.device_id} chamber door is closed; cannot load vials",
                               "call open_door first", official=True)
        super().accept(position, container)

    def release(self, position):
        if self.official_ops:
            if self._under_vacuum:
                raise StationError("ChamberUnderVacuum",
                                   f"{self.device_id} chamber is under vacuum ({self._chamber_pressure_mbar:.2f} mbar); "
                                   "cannot unload vials",
                                   "call aerate and open_door first", official=True)
            if not self._door_open:
                raise StationError("DoorClosed", f"{self.device_id} chamber door is closed; cannot unload vials",
                                   "call open_door first", official=True)
        return super().release(position)

    def run_immediate(self, verb, args):
        if verb == "open_door":
            if self._under_vacuum:
                raise StationError("ChamberUnderVacuum",
                                   f"{self.device_id} chamber is under vacuum ({self._chamber_pressure_mbar:.2f} mbar); "
                                   "cannot open door",
                                   "call aerate first to vent the chamber", official=True)
            self.cell.advance_to(self.cell.time_s + LYO_DOOR_ACTUATION_S)
            self._door_open = True
            return {"door_open": True, "chamber_pressure_mbar": round(self._chamber_pressure_mbar, 4)}
        if verb == "close_door":
            self.cell.advance_to(self.cell.time_s + LYO_DOOR_ACTUATION_S)
            self._door_open = False
            return {"door_open": False, "chamber_pressure_mbar": round(self._chamber_pressure_mbar, 4)}
        raise AssertionError(verb)

    def plan(self, verb, args, settings):
        if verb == "pre_cool":
            if self._accumulated_ice_mg >= LYO_DEFROST_THRESHOLD_MG - 1e-9:
                raise StationError("DefrostRequired",
                                   "condenser ice reached the defrost threshold",
                                   "call defrost to clear condenser ice before pre-cooling", official=True)
            target = args["target_temp_c"]
            delta = max(0.0, self._condenser_temp_c - target)
            duration_s = max(60.0, delta / LYO_PRE_COOL_RATE_C_MIN * 60.0)
            return {"containers": [], "positions": [], "duration_s": round(duration_s, 6), "target_temp_c": target}
        if verb == "leak_test":
            if self._door_open:
                raise StationError("DoorOpen", f"{self.device_id} chamber door is open; cannot run leak_test",
                                   "call close_door first", official=True)
            return {"containers": [], "positions": [], "duration_s": LYO_LEAK_TEST_S}
        if verb == "aerate":
            return {"containers": [], "positions": [], "duration_s": LYO_AERATE_S, "gas": args["gas"]}
        if verb == "defrost":
            if self._under_vacuum:
                raise StationError("ChamberUnderVacuum",
                                   f"{self.device_id} chamber is under vacuum; aerate before defrosting",
                                   "call aerate first", official=True)
            # Use a fixed nominal hot-gas defrost cycle duration independent of hidden condenser ice load.
            return {"containers": [], "positions": [], "duration_s": 300.0}
        if self.official_ops:
            if self._door_open:
                raise StationError("DoorOpen", f"{self.device_id} chamber door is open; cannot start_method",
                                   "call close_door first", official=True)
            if self._condenser_temp_c > LYO_CONDENSER_READY_C + 1e-9:
                raise StationError("CondenserNotReady",
                                   f"{self.device_id} condenser at {self._condenser_temp_c:.1f} °C is above the "
                                   f"{LYO_CONDENSER_READY_C:.1f} °C readiness limit",
                                   "call pre_cool first", official=True)
            if self._accumulated_ice_mg >= LYO_DEFROST_THRESHOLD_MG - 1e-9:
                raise StationError("DefrostRequired",
                                   "condenser ice reached the defrost threshold",
                                   "call defrost before starting another method", official=True)
        if not self.tray:
            raise StationError("CarrierMissing", "no vial is loaded", "load pre-frozen vials")
        ice = 0.0
        for position, container_id in self.tray.items():
            well = self.cell.containers[container_id].well
            if well.volume_ul > 0:
                raise StationError("CommandRejected", f"vial at {position} is not frozen",
                                   "freeze the vials in a separate freezer first (manual 3.1.1)")
            ice += well.amount(ICE)
        if ice > 5e6 or (self.official_ops and self._accumulated_ice_mg + ice > 5e6):
            if self.official_ops:
                raise StationError("CapacityExceeded", "proposed load exceeds available condenser capacity",
                                   "call defrost or load fewer vials")
            raise StationError("CapacityExceeded", f"{ice / 1e6:.2f} kg of ice exceeds the 5 kg condenser",
                               "load fewer vials")
        if not any(step["phase"] == "primary" for step in settings["steps"]):
            raise dc.ValidationError("steps", "the method needs a primary drying step", "add a primary step")
        if settings["product_sensor"] not in self.tray:
            raise StationError("CarrierMissing", f"no vial at the product sensor position {settings['product_sensor']}",
                               "set product_sensor to a loaded position")
        positions = sorted(self.tray)
        simulation = self._simulate([self.cell.containers[self.tray[p]].well for p in positions], positions, settings)
        return {"containers": [self.tray[p] for p in positions], "positions": positions,
                "duration_s": simulation["duration_s"], "simulation": simulation}

    @staticmethod
    def product_temperature(shelf_c, pressure_pa, resistance):
        kc, kp, kd = LYO_HEAT["kc_w_m2k"], LYO_HEAT["kp_w_m2k_pa"], LYO_HEAT["kd_per_pa"]
        kv = kc + kp * pressure_pa / (1 + kd * pressure_pa)
        shelf_k = shelf_c + 273.15
        low = 180.0
        if ice_vapour_pressure_pa(shelf_k) <= pressure_pa:
            return shelf_c, 0.0
        high = shelf_k
        for _ in range(40):
            middle = (low + high) / 2
            heat = kv * VIAL_AREAS_M2["vial"] * (shelf_k - middle)
            mass = VIAL_AREAS_M2["product"] * max(0.0, ice_vapour_pressure_pa(middle) - pressure_pa) / resistance
            if heat > DH_SUBLIMATION * mass:
                low = middle
            else:
                high = middle
        tp = (low + high) / 2
        return tp - 273.15, VIAL_AREAS_M2["product"] * max(0.0, ice_vapour_pressure_pa(tp) - pressure_pa) / resistance

    def _simulate(self, wells, positions, settings, stop_s=None):
        dt = 60.0
        steps = settings["steps"]
        sensor = positions.index(settings["product_sensor"])
        state = [{"well": w, "ice0": w.amount(ICE), "collapsed_mg": w.amount(EXCIPIENT) * w.property(EXCIPIENT, "collapsed")}
                 for w in wells]
        log_rows, events = [], []
        shelf = steps[0]["shelf_temperature"]
        t, protection, pdt_since, primary_end = 0.0, False, None, None
        max_flux = 0.0
        condenser_mg = 0.0
        index = 0
        step_end = steps[0]["term"] * 60.0
        events.append({"time_min": 0.0, "event": "step_started", "step": 1})
        collapse_true = MATERIALS[EXCIPIENT]["collapse_c"]
        k_ref, ea = LYO_DESORPTION["k_ref_per_s"], LYO_DESORPTION["ea_kj"] * 1e3
        if self.official_ops:
            limit = float("inf") if stop_s is None else stop_s
        else:
            total_s = sum(step["term"] for step in steps) * 60.0
            limit = total_s if stop_s is None else min(stop_s, total_s)
        next_tick = dt
        last_pressure_pa = None
        while t < limit - 1e-9:
            step = steps[index]
            check_pdt = step["phase"] == "primary" and settings["pressure_difference_test"]
            if self.official_ops:
                # Keep the method clock grid and subdivide at actual controller boundaries.
                boundary = min(next_tick, step_end)
                if check_pdt and pdt_since is not None and primary_end is None:
                    pdt_due = pdt_since + settings["pdt_term"] * 60.0
                    if t < pdt_due < boundary:
                        boundary = pdt_due
                end = min(boundary, limit)
                if end <= t:
                    raise RuntimeError("Official freeze-drying integration must move forward")
                step_dt = end - t
                # A cancellation tail settles material but does not add a controller observation.
                check_pdt = check_pdt and end >= boundary - 1e-9
            else:
                step_dt = min(dt, limit - t)
            pressure_pa = step["pressure"] * 100.0 if step["pressure_zone"] == "regulated" else 3.0
            last_pressure_pa = pressure_pa
            target = step["shelf_temperature"]
            if protection and step["phase"] == "primary":
                shelf -= 0.5 * step_dt / 60.0
            elif shelf < target:
                shelf = min(target, shelf + 3.0 * step_dt / 60.0)
            else:
                shelf = max(target, shelf - 3.0 * step_dt / 60.0)
            flux_total, sensor_c = 0.0, shelf
            for i, item in enumerate(state):
                well = item["well"]
                ice = well.amount(ICE)
                if ice > 0:
                    thickness0 = item["ice0"] / 1e6 / (917.0 * VIAL_AREAS_M2["product"])
                    dried = thickness0 * (1 - ice / item["ice0"])
                    resistance = LYO_RESISTANCE["r0"] + LYO_RESISTANCE["a1"] * dried / (1 + LYO_RESISTANCE["a2"] * dried)
                    tp, rate = self.product_temperature(shelf, pressure_pa, resistance)
                    removed = min(ice, rate * step_dt * 1e6)
                    if tp > collapse_true and well.amount(EXCIPIENT):
                        item["collapsed_mg"] += removed / item["ice0"] * well.amount(EXCIPIENT)
                    collapsed = min(1.0, item["collapsed_mg"] / well.amount(EXCIPIENT)) if well.amount(EXCIPIENT) else 0.0
                    parts = dict(well.components)
                    if EXCIPIENT in parts:
                        parts[EXCIPIENT] = replace(parts[EXCIPIENT], properties=sample_state.FrozenMap(
                            dict(parts[EXCIPIENT].properties) | {"collapsed": collapsed}))
                    well = replace(_with(replace(well, components=sample_state.components(parts)), **{ICE: ice - removed}))
                    condenser_mg += removed
                    flux_total += removed / step_dt
                else:
                    tp = shelf
                    water = well.amount(WATER)
                    aw = min(0.99, pressure_pa / saturation_pressure_pa(max(shelf, -60.0)))
                    target_water = equilibrium_water(well, aw)
                    collapsed = well.property(EXCIPIENT, "collapsed") if well.amount(EXCIPIENT) else 0.0
                    k = k_ref * exp(-ea / R_GAS * (1 / (shelf + 273.15) - 1 / (LYO_DESORPTION["t_ref_c"] + 273.15)))
                    k *= 1 - LYO_DESORPTION["collapse_factor"] * collapsed
                    new = target_water + (water - target_water) * exp(-k * step_dt) if water > target_water else water
                    condenser_mg += water - new
                    flux_total += (water - new) / step_dt
                    well = _with(well, **{WATER: new})
                item["well"] = well
                if i == sensor:
                    sensor_c = tp
            if self.official_ops:
                t = end
                if t >= next_tick - 1e-9:
                    next_tick += dt
            else:
                t += step_dt
            max_flux = max(max_flux, flux_total)
            fraction = flux_total / (flux_total + 0.05 * max_flux) if max_flux > 0 else 0.0
            pirani = pressure_pa * (1 + (LYO_PIRANI - 1) * fraction)
            if step["phase"] == "primary" and settings["temperature_action"] == "sample_protection":
                threshold = settings["collapse_temperature"] - settings["safety_temperature"]
                if not protection and sensor_c > threshold:
                    protection = True
                    events.append({"time_min": round(t / 60.0, 2), "event": "sample_protection_on", "step": index + 1})
                elif protection and sensor_c < threshold - 1.0:
                    protection = False
                    events.append({"time_min": round(t / 60.0, 2), "event": "sample_protection_off", "step": index + 1})
            if abs(t - round(t)) < 1e-6 and int(round(t)) % 300 == 0:
                log_rows.append({"time_min": round(t / 60.0, 2), "step": index + 1, "phase": step["phase"],
                                 "shelf_temperature_c": round(shelf + self.noise(0.1), 1),
                                 "product_temperature_c": round(sensor_c + self.noise(0.1), 1),
                                 "condenser_temperature_c": round(-85.0 + 2.0 * fraction + self.noise(0.1), 1),
                                 "pressure_capacitive_mbar": round(pressure_pa / 100.0 + self.noise(0.0005), 4),
                                 "pressure_pirani_mbar": round(pirani / 100.0 + self.noise(0.0005), 4)})
            advance = t >= step_end - 1e-9
            next_index = index + 1
            if check_pdt:
                if (pirani - pressure_pa) / 100.0 < settings["pdt_limit"]:
                    pdt_since = t if pdt_since is None else pdt_since
                    dwell_s = settings["pdt_term"] * 60.0
                    dwell_met = t >= pdt_since + dwell_s if self.official_ops else t - pdt_since >= dwell_s
                    if dwell_met and primary_end is None:
                        primary_end = t
                        events.append({"time_min": round(t / 60.0, 2), "event": "pressure_difference_passed",
                                       "step": index + 1})
                        while next_index < len(steps) and steps[next_index]["phase"] == "primary":
                            next_index += 1
                        if not self.official_ops:
                            index = next_index - 1
                        advance = True
                else:
                    pdt_since = None
            if advance:
                if next_index >= len(steps) or (self.official_ops and t >= limit - 1e-9):
                    break
                index = next_index
                if self.official_ops and steps[index]["phase"] != "primary":
                    # The pressure-difference observation window exists only during primary drying.
                    pdt_since = None
                step_end = t + steps[index]["term"] * 60.0
                events.append({"time_min": round(t / 60.0, 2), "event": "step_started", "step": index + 1})
        events.append({"time_min": round(t / 60.0, 2), "event": "method_end", "step": index + 1})
        return {"duration_s": t, "wells": [item["well"] for item in state], "log": log_rows, "events": events,
                "primary_end_s": primary_end, "condenser_mg": condenser_mg, "last_pressure_pa": last_pressure_pa}

    def finish(self, job_id, elapsed_s, error):
        verb = self.jobs[job_id]["command"]
        plan = self._hidden[job_id]["plan"]
        if verb == "pre_cool":
            target = plan["target_temp_c"]
            fraction = min(1.0, max(0.0, elapsed_s / max(plan["duration_s"], 1e-9)))
            self._condenser_temp_c = round(self._condenser_temp_c + (target - self._condenser_temp_c) * fraction, 2)
            if error:
                return None
            return {"condenser_temperature_c": self._condenser_temp_c,
                    "pre_cooled": self._condenser_temp_c <= LYO_CONDENSER_READY_C + 1e-9}
        if verb == "leak_test":
            duration_s = max(plan["duration_s"], 1e-9)
            completed = not error and elapsed_s >= duration_s - 1e-9
            if elapsed_s > 1e-9:
                start_p = 0.1
                rate = max(0.001, LYO_NOMINAL_LEAK_MBAR_MIN + self.noise(0.0005))
                end_p = start_p + rate * (elapsed_s / 60.0)
                self._under_vacuum = True
                self._chamber_pressure_mbar = round(end_p, 4)
            else:
                start_p = self._chamber_pressure_mbar
                end_p = self._chamber_pressure_mbar
                rate = None
            if error:
                return None
            if not completed:
                return {"pressure_rise_mbar_per_min": None if rate is None else round(rate, 5),
                        "start_pressure_mbar": round(start_p, 4),
                        "end_pressure_mbar": round(end_p, 4),
                        "limit_mbar_per_min": LYO_LEAK_LIMIT_MBAR_MIN,
                        "passed": False,
                        "completed": False}
            rounded_rate = round(rate, 5)
            self._last_leak_rate_mbar_min = rounded_rate
            return {"pressure_rise_mbar_per_min": rounded_rate,
                    "start_pressure_mbar": round(start_p, 4),
                    "end_pressure_mbar": round(end_p, 4),
                    "limit_mbar_per_min": LYO_LEAK_LIMIT_MBAR_MIN,
                    "passed": rate <= LYO_LEAK_LIMIT_MBAR_MIN,
                    "completed": True}
        if verb == "aerate":
            duration_s = max(plan["duration_s"], 1e-9)
            fraction = min(1.0, max(0.0, elapsed_s / duration_s))
            start_p = self._chamber_pressure_mbar
            new_p = start_p + (1013.25 - start_p) * fraction
            self._chamber_pressure_mbar = round(new_p, 4)
            if new_p >= 1013.25 - 0.1:
                self._under_vacuum = False
            if fraction > 0.0:
                self._atmosphere_gas = plan["gas"]
            if error:
                return None
            return {"gas": plan["gas"], "chamber_pressure_mbar": self._chamber_pressure_mbar,
                    "under_vacuum": self._under_vacuum}
        if verb == "defrost":
            duration_s = max(plan["duration_s"], 1e-9)
            fraction = min(1.0, max(0.0, elapsed_s / duration_s))
            melted = self._accumulated_ice_mg * fraction
            self._accumulated_ice_mg = 0.0 if fraction >= 1.0 - 1e-9 else max(0.0, self._accumulated_ice_mg - melted)
            self._condenser_temp_c = round(self._condenser_temp_c + (20.0 - self._condenser_temp_c) * fraction, 2)
            if error:
                return None
            return {"melted_ice_mg": round(melted, 3), "condenser_temperature_c": self._condenser_temp_c,
                    "accumulated_ice_mg": round(self._accumulated_ice_mg, 3),
                    "defrost_required": self._accumulated_ice_mg >= LYO_DEFROST_THRESHOLD_MG - 1e-9}
        settings = self.jobs[job_id]["parameters"]["settings"]
        simulation = plan["simulation"]
        if elapsed_s < simulation["duration_s"] - 1e-9:
            simulation = self._simulate([self.cell.containers[cid].well for cid in plan["containers"]],
                                        plan["positions"], settings, stop_s=elapsed_s)
        for container_id, well in zip(plan["containers"], simulation["wells"], strict=True):
            self.cell.containers[container_id].well = well
        self.cell.ledger["condenser_water_mg"] += simulation["condenser_mg"]
        if self.official_ops:
            self._accumulated_ice_mg += simulation["condenser_mg"]
            if simulation["duration_s"] > 1e-9 and simulation.get("last_pressure_pa") is not None:
                self._under_vacuum = True
                self._chamber_pressure_mbar = round(simulation["last_pressure_pa"] / 100.0, 4)
        if error:
            return None
        end = simulation["primary_end_s"]
        return {"log": simulation["log"], "events": simulation["events"],
                "primary_drying_end_min": None if end is None else round(end / 60.0, 2)}


# ================================================================ CHEM-198 BINDER KBF 115

KBF_SOURCE = ("BINDER KBF 115 data sheet 2022 (climate mode 10 to 70 °C and 10 to 80 %RH; without humidity 0 to 70 °C); "
              "E7 controller manual 7001-0569 (time programs with sections, data logger 60 to 3600 s)")
KBF_NOISE = _register("binder_kbf.sensor_noise", value={"temperature_k": 0.1, "humidity_rh": 0.5}, unit="K, %RH",
                      evidence="spec", source="temporal fluctuation 0.1 K at 40 °C and humidity fluctuation 2 %RH "
                                              "(data sheet); logger noise of this project",
                      affects="记录器读数波动")
KBF_DOOR_ACTUATION_S = _register("binder_kbf.door_actuation_s", value=2.0, unit="s", evidence="assumption",
                                 source="synthetic chamber door open/close actuation time",
                                 affects="恒温恒湿箱开关门耗时")
KBF_DOOR_AIR_MIX = _register("binder_kbf.door_air_mix_fraction", value=0.65, unit="1", evidence="assumption",
                             source="synthetic air exchange fraction shifting chamber T/RH toward ambient when door opens",
                             affects="开门造成的温湿度瞬时扰动幅度")
KBF_RECOVERY_TAU_S = _register("binder_kbf.recovery_tau_s",
                               value={"fast": 120.0, "standard": 300.0, "gentle": 600.0},
                               unit="s", evidence="assumption",
                               source="synthetic exponential T/RH recovery time constant by door_recovery_mode",
                               affects="关门后或运行中温湿度回稳速率及 MKT 积分")
KBF_EQUILIBRATE_S = _register("binder_kbf.equilibrate_duration_s",
                              value={"fast": 180.0, "standard": 360.0, "gentle": 600.0},
                              unit="s", evidence="assumption",
                              source="synthetic equilibration cycle duration per door_recovery_mode",
                              affects="主动稳定程序耗时")
KBF_CONDENSATION_WATER_MG = _register("binder_kbf.condensation_water_mg", value=12.0, unit="mg",
                                      evidence="assumption",
                                      source="synthetic condensed water deposited onto an open dish during rapid cooling without condensation_guard",
                                      affects="未启用防凝露保护降温时的开放样品盘凝露吸水")


class ClimateChamber(Station):
    KEY = "binder_kbf"
    DEFAULT_ID = "kbf"
    CHEM_ID = "CHEM-198"
    LABEL = "BINDER KBF 115 constant climate chamber"
    POSITIONS = tuple(range(1, 25))
    FORMATS = ("stability_dish", "stability_vial", "stock_vial", "xrd_holder", "dvs_pan", "lyo_vial")
    CANCEL = True
    FIDELITY = {"note": "固定值模式和时间程序控制箱内温湿度，存放样品经积分时钟受温湿度作用（吸湿、降解）。开门恢复、气候图限制和控制动态未建模；2 层搁板 24 个位置为示意。",
                "source": "https://binder-world.com/uk-en/product/kbf-115"}
    SECTION = {
        "duration": _s("number", "section duration", unit="s", minimum=1.0, maximum=359999.0, evidence="spec",
                       source=KBF_SOURCE, affects="程序段时长"),
        "temperature": _s("number", "section temperature setpoint", unit="°C", minimum=10.0, maximum=70.0,
                          evidence="spec", source=KBF_SOURCE, affects="存放温度"),
        "humidity": _s("number", "section humidity setpoint", unit="%RH", minimum=10.0, maximum=80.0, evidence="spec",
                       source=KBF_SOURCE, affects="存放湿度"),
    }
    SETTINGS = {
        "temperature": _s("number", "fixed-value temperature setpoint", unit="°C", minimum=0.0, maximum=70.0,
                          default=25.0, evidence="spec", source=KBF_SOURCE, affects="存放温度：降解速率"),
        "humidity": _s("number", "fixed-value humidity setpoint (with humidity control)", unit="%RH", minimum=10.0,
                       maximum=80.0, default=60.0, evidence="spec", source=KBF_SOURCE, affects="存放湿度：吸水和降解"),
        "humidity_control": _s("boolean", "humidity control on (climate mode) or off (dry mode)", enum=[True, False],
                               default=True, evidence="spec", source=KBF_SOURCE, affects="关闭时湿度由室内空气决定"),
        "logger_interval": _s("number", "data logger interval", unit="s", minimum=60.0, maximum=3600.0, default=600.0,
                              evidence="spec", source=KBF_SOURCE, affects="程序记录点数"),
    }
    OFFICIAL_OPS_SETTINGS = {
        "condensation_guard": _s("boolean", "prevent dew-point condensation during rapid cooling or recovery",
                                 enum=[True, False], default=True, evidence="spec",
                                 source=KBF_SOURCE + ": condensation guard during temperature changes",
                                 affects="关闭且发生快速降温时可能在开放样品中引入凝露"),
        "door_recovery_mode": _s("string", "chamber recovery speed after door closure",
                                 enum=["fast", "standard", "gentle"], default="standard", evidence="assumption",
                                 source=KBF_SOURCE + ": recovery profiles after door openings",
                                 affects="关门后的温湿度回稳时间常数与 MKT 积分"),
    }
    OFFICIAL_OPS_IMMEDIATE = {
        "open_door": {"description": "open the chamber door (disturbs temperature/humidity toward ambient air; allowed while running or faulted)",
                      "arguments": {}, "allow_faulted": True, "allow_running": True},
        "close_door": {"description": "close the chamber door (allowed while running or faulted)",
                       "arguments": {}, "allow_faulted": True, "allow_running": True},
    }
    OFFICIAL_OPS_COMMANDS = {
        "equilibrate": {"arguments": {
            "duration_s": spec("number", "equilibration duration (defaults to door_recovery_mode cycle)",
                               unit="s", minimum=10.0, maximum=3600.0, required=False, evidence="assumption",
                               source=KBF_SOURCE, affects="稳定等待时长"),
        }, "description": "recover chamber temperature and humidity to the fixed-value setpoints after door closure"},
    }
    COMMANDS = {"run_program": {"arguments": {"sections": spec("records", "program sections in order", fields=SECTION,
                                                               min_items=1, max_items=100)},
                                "description": "run a time program (step transitions); after the last section the "
                                               "chamber returns to the fixed-value setpoints"}}
    RESULTS = {
        "log": "data logger record of the program",
        "log[].time_s": "time since the program start (s)",
        "log[].temperature_c": "chamber temperature (°C)",
        "log[].humidity_rh": "chamber humidity (%RH)",
        "mean_kinetic_temperature_c": "mean kinetic temperature of the logged temperatures, ΔH 83.144 kJ/mol (°C)",
        "duration_s": "time the program ran (s)",
    }
    STATUS = {"chamber_temperature_c": "current chamber temperature setpoint (°C)",
              "chamber_humidity_rh": "current chamber humidity (%RH)"}
    MANUAL = {
        "purpose": "Stability storage of samples at ICH climatic conditions such as 25 °C/60 %RH, 30 °C/65 %RH and "
                   "40 °C/75 %RH.",
        "principle": "Open dishes take up or lose water towards the equilibrium of the chamber air; closed vials keep "
                     "their water. Compound degradation speeds up with temperature and with the water activity of the "
                     "sample. Samples can be placed and removed while the chamber runs; the chamber holds the "
                     "fixed-value setpoint, or the current section of a running program.",
        "operation": "Set the fixed-value temperature and humidity (set_parameters) and load samples on the shelves, "
                     "or run_program for timed sections. Remove samples at the pull points and analyse them.",
        "preconditions": ["humidity control needs a temperature of at least 10 °C"],
    }

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        self._chamber = (25.0, 0.60)
        self._door_open = False
        self._equilibrated = True
        self._condensation_events = 0

    def open_door(self):
        return self.execute_immediate("open_door", {})

    def close_door(self):
        return self.execute_immediate("close_door", {})

    def _ambient_air(self):
        air = self.cell.environment or SEALING_AIR
        return air["temperature_c"], air["relative_humidity"]

    def _disturb_toward_ambient(self):
        temp, rh = self._chamber
        air_t, air_rh = self._ambient_air()
        self._chamber = (
            round(temp + KBF_DOOR_AIR_MIX * (air_t - temp), 3),
            min(1.0, max(0.0, rh + KBF_DOOR_AIR_MIX * (air_rh - rh))),
        )

    def accept(self, position, container):
        if self.official_ops and not self._door_open:
            raise StationError("DoorClosed", f"{self.device_id} chamber door is closed; open before loading",
                               "call open_door first", official=True)
        super().accept(position, container)

    def release(self, position):
        if self.official_ops and not self._door_open:
            raise StationError("DoorClosed", f"{self.device_id} chamber door is closed; open before unloading",
                               "call open_door first", official=True)
        return super().release(position)

    def run_immediate(self, verb, args):
        if verb == "open_door":
            for container_id in self.tray.values():
                self.cell._touch(container_id)
            self._door_open = True
            self._equilibrated = False
            self._disturb_toward_ambient()
            if self.active is not None and self.active in self._hidden:
                self._hidden[self.active].setdefault("disturbances", []).append(
                    (self.cell.time_s, True, self._chamber))
            self.cell.advance_to(self.cell.time_s + KBF_DOOR_ACTUATION_S)
            return {"door_open": True, **self.extra_state()}
        if verb == "close_door":
            for container_id in self.tray.values():
                self.cell._touch(container_id)
            self._door_open = False
            if self.active is not None and self.active in self._hidden:
                self._hidden[self.active].setdefault("disturbances", []).append(
                    (self.cell.time_s, False, self._chamber))
            self.cell.advance_to(self.cell.time_s + KBF_DOOR_ACTUATION_S)
            return {"door_open": False, **self.extra_state()}
        raise AssertionError(verb)

    def loading_while_running(self):
        return True

    def check_settings(self, settings):
        if settings["humidity_control"] and settings["temperature"] < 10.0:
            raise dc.ValidationError("temperature", "humidity control needs at least 10 °C",
                                     "raise the temperature or switch humidity_control off")

    def set_parameters(self, given):
        self.cell.sync()
        for container_id in self.tray.values():
            self.cell._touch(container_id)
        out = super().set_parameters(given)
        if not self.official_ops:
            self._chamber = self._fixed()
        elif not self._door_open and self._equilibrated:
            target = self._fixed()
            prev_t, prev_rh = self._chamber
            if abs(target[0] - prev_t) > 1e-6 or abs(target[1] - prev_rh) > 1e-6:
                self._equilibrated = False
            self._chamber = target
        return out

    def _fixed(self):
        settings = self.resolve_settings({})
        if settings["humidity_control"]:
            return settings["temperature"], settings["humidity"] / 100.0
        air = self.cell.environment or SEALING_AIR
        vapour = saturation_pressure_pa(air["temperature_c"]) * air["relative_humidity"]
        return settings["temperature"], min(1.0, vapour / saturation_pressure_pa(settings["temperature"]))

    def container_conditions(self, position):
        temperature, humidity = self._chamber
        return sample_clock.Conditions(temperature_c=temperature, relative_humidity=humidity)

    def extra_state(self):
        temperature, humidity = self._chamber
        out = {"chamber_temperature_c": round(temperature, 2) if self.official_ops else temperature,
               "chamber_humidity_rh": round(humidity * 100.0, 2)}
        if self.official_ops:
            out["door_open"] = self._door_open
            out["equilibrated"] = self._equilibrated
            out["condensation_events"] = self._condensation_events
        return out

    def plan(self, verb, args, settings):
        if verb == "equilibrate":
            if self._door_open:
                raise StationError("DoorOpen", f"{self.device_id} chamber door is open; close before equilibrating",
                                   "call close_door first", official=True)
            duration = args.get("duration_s")
            if duration is None:
                duration = KBF_EQUILIBRATE_S[settings["door_recovery_mode"]]
            return {"containers": [], "duration_s": float(duration), "verb": "equilibrate",
                    "start_chamber": self._chamber, "target_chamber": self._fixed(),
                    "condensation_guard": settings["condensation_guard"]}
        if self.official_ops and self._door_open:
            raise StationError("DoorOpen", f"{self.device_id} chamber door is open; close before running program",
                               "call close_door first", official=True)
        sections = args["sections"]
        return {"containers": [], "duration_s": sum(section["duration"] for section in sections),
                "sections": sections, "verb": "run_program"}

    def on_start(self, job_id, plan):
        if plan.get("verb") == "equilibrate":
            self._hidden[job_id]["boundaries"] = []
            self._hidden[job_id]["section"] = 0
            return
        self._hidden[job_id]["start_chamber"] = self._chamber
        self._hidden[job_id]["was_equilibrated"] = self._equilibrated
        self._hidden[job_id]["disturbances"] = []
        if not self.official_ops or not self._door_open:
            self._set_chamber(plan["sections"][0])
        self._hidden[job_id]["section"] = 0
        self._hidden[job_id]["boundaries"] = []
        t = self.jobs[job_id]["started_s"]
        for section in plan["sections"]:
            t += section["duration"]
            self._hidden[job_id]["boundaries"].append(round(t, 6))

    def _set_chamber(self, section):
        for container_id in self.tray.values():
            self.cell._touch(container_id)
        if self.official_ops and self._door_open:
            return
        prev_t, prev_rh = self._chamber
        new_t, new_rh = section["temperature"], section["humidity"] / 100.0
        settings = self.resolve_settings({})
        if self.official_ops and not settings["condensation_guard"] and prev_t - new_t >= 5.0 and prev_rh >= 0.55:
            self._condensation_events += 1
            for container_id in self.tray.values():
                c = self.cell.containers[container_id]
                if c.plate.seal == "none":
                    c.well = _with(c.well, **{WATER: c.well.amount(WATER) + KBF_CONDENSATION_WATER_MG})
        self._chamber = (new_t, new_rh)

    def next_event(self, now, until):
        if self.active is None:
            return None
        hidden = self._hidden[self.active]
        boundaries = hidden["boundaries"][hidden["section"]:-1]
        candidates = [t for t in boundaries if t > now - 1e-9]
        end = super().next_event(now, until)
        return min(candidates + [end]) if candidates else end

    def on_event(self, time_s):
        hidden = self._hidden[self.active]
        boundaries = hidden["boundaries"]
        if hidden["fault_s"] is None and boundaries and hidden["section"] < len(boundaries) - 1 and \
                abs(boundaries[hidden["section"]] - time_s) < 1e-6:
            hidden["section"] += 1
            self._set_chamber(hidden["plan"]["sections"][hidden["section"]])
            return
        super().on_event(time_s)

    def finish(self, job_id, elapsed_s, error):
        for container_id in self.tray.values():
            self.cell._touch(container_id)
        settings = self.jobs[job_id]["parameters"]["settings"]
        plan = self._hidden[job_id]["plan"]
        if plan.get("verb") == "equilibrate":
            duration = max(plan["duration_s"], 1e-9)
            frac = min(1.0, max(0.0, elapsed_s / duration))
            t0, rh0 = plan["start_chamber"]
            tt, rht = plan["target_chamber"]
            disturbances = self._hidden[job_id].get("disturbances", [])
            if disturbances:
                started_s = self.jobs[job_id]["started_s"]
                end_t = started_s + max(0.0, elapsed_s)
                tau = max(KBF_RECOVERY_TAU_S[settings["door_recovery_mode"]], 1.0)
                air_t, air_rh = self._ambient_air()
                cur_t, cur_rh = t0, rh0
                cur_time, opened, had_dist = started_s, False, False

                def step_seg(dt):
                    nonlocal cur_t, cur_rh
                    if dt <= 0:
                        return
                    if opened:
                        b = 1.0 - exp(-dt / tau)
                        cur_t += (air_t - cur_t) * b
                        cur_rh += (air_rh - cur_rh) * b
                    elif had_dist:
                        b = 1.0 - exp(-dt / tau)
                        cur_t += (tt - cur_t) * b
                        cur_rh += (rht - cur_rh) * b
                    else:
                        f0 = min(1.0, max(0.0, (cur_time - started_s) / duration))
                        f1 = min(1.0, max(0.0, (cur_time + dt - started_s) / duration))
                        if f1 > f0:
                            rem = max(1.0 - f0, 1e-9)
                            step_f = min(1.0, (f1 - f0) / rem)
                            cur_t += (tt - cur_t) * step_f
                            cur_rh += (rht - cur_rh) * step_f

                for ev_t, ev_open, ev_chamber in disturbances:
                    if ev_t > end_t + 1e-9:
                        break
                    step_seg(min(ev_t, end_t) - cur_time)
                    cur_time = max(cur_time, min(ev_t, end_t))
                    opened = ev_open
                    if ev_open:
                        had_dist = True
                        cur_t += KBF_DOOR_AIR_MIX * (air_t - cur_t)
                        cur_rh = min(1.0, max(0.0, cur_rh + KBF_DOOR_AIR_MIX * (air_rh - cur_rh)))
                step_seg(end_t - cur_time)
                self._chamber = (cur_t, cur_rh)
                within_tol = abs(cur_t - tt) <= 0.5 and abs(cur_rh - rht) <= 0.02
                completed = not error and elapsed_s >= duration - 1e-9 and not self._door_open and within_tol
                if completed:
                    self._equilibrated = True
            else:
                if elapsed_s > 1e-9:
                    if not plan["condensation_guard"] and t0 - tt >= 5.0 and rh0 >= 0.55 and not error and frac >= 1.0 - 1e-9:
                        self._condensation_events += 1
                        for container_id in self.tray.values():
                            c = self.cell.containers[container_id]
                            if c.plate.seal == "none":
                                c.well = _with(c.well, **{WATER: c.well.amount(WATER) + KBF_CONDENSATION_WATER_MG})
                    self._chamber = (t0 + (tt - t0) * frac, rh0 + (rht - rh0) * frac)
                completed = not error and elapsed_s >= duration - 1e-9 and not self._door_open
                if completed:
                    self._chamber = plan["target_chamber"]
                    self._equilibrated = True
            if error:
                return None
            return {"chamber_temperature_c": round(self._chamber[0], 2),
                    "chamber_humidity_rh": round(self._chamber[1] * 100.0, 2),
                    "equilibrated": self._equilibrated}
        sections = plan["sections"]
        started_s = self.jobs[job_id]["started_s"]
        disturbances = self._hidden[job_id].get("disturbances", [])
        tau = KBF_RECOVERY_TAU_S[settings["door_recovery_mode"]] if self.official_ops else 0.0
        log_rows, t, arrhenius = [], 0.0, []
        interval = settings["logger_interval"]
        while t <= elapsed_s + 1e-9:
            clock, section = 0.0, sections[-1]
            for candidate in sections:
                clock += candidate["duration"]
                if t < clock:
                    section = candidate
                    break
            target_t = section["temperature"]
            target_rh = section["humidity"]
            if self.official_ops and (disturbances or not self._hidden[job_id].get("was_equilibrated", True)):
                abs_t = started_s + t
                door_open_at_t = False
                last_state_t = started_s
                ref_chamber = self._hidden[job_id].get("start_chamber", (target_t, target_rh / 100.0))
                for ev_t, opened, ev_chamber in disturbances:
                    if ev_t <= abs_t + 1e-9:
                        door_open_at_t = opened
                        last_state_t = ev_t
                        ref_chamber = ev_chamber
                if door_open_at_t:
                    base_t, base_rh = ref_chamber[0], ref_chamber[1] * 100.0
                else:
                    dt_rec = max(0.0, abs_t - last_state_t)
                    blend_rec = 1.0 - exp(-dt_rec / tau) if tau > 0 else 1.0
                    base_t = ref_chamber[0] + (target_t - ref_chamber[0]) * blend_rec
                    base_rh = ref_chamber[1] * 100.0 + (target_rh - ref_chamber[1] * 100.0) * blend_rec
            else:
                base_t, base_rh = target_t, target_rh
            temperature = base_t + self.noise(KBF_NOISE["temperature_k"])
            log_rows.append({"time_s": round(t, 3), "temperature_c": round(temperature, 2),
                             "humidity_rh": round(base_rh + self.noise(KBF_NOISE["humidity_rh"]), 2)})
            arrhenius.append(exp(-MKT_DH_J_MOL / (R_GAS * (temperature + 273.15))))
            t += interval
        if not self.official_ops:
            self._chamber = self._fixed()
        elif not self._door_open and self._equilibrated:
            self._chamber = self._fixed()
        if error:
            return None
        mkt = MKT_DH_J_MOL / R_GAS / (-log(sum(arrhenius) / len(arrhenius))) - 273.15
        return {"log": log_rows, "mean_kinetic_temperature_c": round(mkt, 2), "duration_s": round(elapsed_s, 3)}


# ================================================================ CHEM-060 Cytiva NanoAssemblr Ignite

IGNITE_SOURCE = ("NanoAssemblr Ignite user manual NIN1134 (recipe: total flow rate, flow rate ratio, total volume, "
                 "start and end waste, dilution); simulation ranges: total flow below 20 mL/min, ratio 1 to 10, volume 1 to 20 mL, dilution 0 to 10")
IGNITE_SIZE = _register("ignite.size_model", value={"d_ref_nm": 75.0, "tfr_exponent": 0.18, "frr_exponent": 0.45,
                                                     "lipid_exponent": 0.15, "batch_cv": 0.03},
                        unit="nm, 1", evidence="assumption",
                        source="direction from microfluidic LNP studies: size falls with higher flow rate ratio and "
                               "total flow rate (Roces et al., Pharmaceutics 12 (2020) 1095; Belliveau et al., Mol. "
                               "Ther. Nucleic Acids 1 (2012) e37); synthetic power-law coefficients",
                        affects="粒径随总流速、流速比和脂质浓度变化")
IGNITE_PDI = _register("ignite.pdi_model", value={"floor": 0.06, "slow_mixing": 0.25, "tfr_scale": 2.0, "frr_term": 0.04},
                       unit="1, mL/min", evidence="assumption",
                       source="slow mixing at low total flow broadens the distribution (same studies); synthetic values",
                       affects="PDI 随低流速升高")
IGNITE_EE = _register("ignite.encapsulation_model", value={"maximum": 0.97, "np_scale": 2.0, "amine_umol_mg": 1.5,
                                                            "phosphate_umol_mg": 3.0},
                      unit="1, 1, µmol/mg", evidence="assumption",
                      source="encapsulation rises with the N/P charge ratio of ionisable lipid to cargo; synthetic "
                             "charge densities of lipid blend L and cargo P", affects="包封率随 N/P 比")

# Standalone official_ops evidence table (kept out of physchem_devices.PARAMETERS to preserve
# the frozen parameter_evidence.md baseline and parameter_registry_checks table coverage).
IGNITE_OFFICIAL_OPS_EVIDENCE = {
    "ignite.official_ops.min_prime_ml": {
        "value": 0.2, "unit": "mL", "evidence": "assumption",
        "source": "Cytiva NanoAssemblr Ignite fluidic priming threshold of this project",
        "affects": "流路灌注达标阈值",
    },
    "ignite.official_ops.min_purge_ml": {
        "value": 0.2, "unit": "mL", "evidence": "assumption",
        "source": "Cytiva NanoAssemblr Ignite bubble-purge threshold of this project",
        "affects": "微通道排气泡达标阈值",
    },
    "ignite.official_ops.unprimed_size_mult": {
        "range": (1.45, 1.75), "unit": "1", "evidence": "assumption",
        "source": "hidden LNP diameter inflation when lines are unprimed (S2 evaluator only)",
        "affects": "未灌注流路导致 LNP 粒径显著增大",
    },
    "ignite.official_ops.air_slug_pdi_penalty": {
        "range": (0.18, 0.28), "unit": "1", "evidence": "assumption",
        "source": "hidden PDI degradation from air slugs in unprimed cartridge (S2 evaluator only)",
        "affects": "未灌注流路导致 PDI 飙升",
    },
    "ignite.official_ops.unprimed_ee_factor": {
        "range": (0.55, 0.72), "unit": "1", "evidence": "assumption",
        "source": "hidden encapsulation loss when lines are unprimed (S2 evaluator only)",
        "affects": "未灌注流路导致包封率大幅下跌",
    },
    "ignite.official_ops.bubble_size_mult": {
        "range": (1.30, 1.55), "unit": "1", "evidence": "assumption",
        "source": "hidden LNP diameter inflation from unpurged microbubbles (S2 evaluator only)",
        "affects": "未排气泡导致 LNP 粒径增大",
    },
    "ignite.official_ops.bubble_pdi_penalty": {
        "range": (0.12, 0.20), "unit": "1", "evidence": "assumption",
        "source": "hidden PDI broadening from unpurged microbubbles (S2 evaluator only)",
        "affects": "未排气泡导致 PDI 劣化",
    },
    "ignite.official_ops.bubble_ee_factor": {
        "range": (0.68, 0.82), "unit": "1", "evidence": "assumption",
        "source": "hidden encapsulation loss from unpurged microbubbles (S2 evaluator only)",
        "affects": "未排气泡导致包封率下降",
    },
    "ignite.official_ops.min_start_waste_ml": {
        "value": 0.15, "unit": "mL", "evidence": "assumption",
        "source": "minimum start waste diversion to exclude non-steady startup slug of this project",
        "affects": "启动废液不足导致非稳态流混入产品管",
    },
}

_IGNITE_OFFICIAL_ERRORS = {
    "AccessOpen": "The Ignite lid is open; call close_lid before cartridge verification, priming, purging or running.",
    "DoorClosed": "The Ignite lid is closed; call open_lid before loading or unloading syringes, tubes or cartridges.",
    "CartridgeMissing": "No disposable mixing cartridge is installed; call load_cartridge with the lid open.",
    "CartridgeAlreadyUsed": "The installed cartridge has already been used; eject it and install a fresh cartridge.",
    "CartridgeNotVerified": "The installed cartridge has not been verified; call verify_cartridge with the lid closed.",
}


class _IgniteOfficialError(dc.DefinedExecutionError):
    """DefinedExecutionError for NanoAssemblr Ignite official_ops interlocks."""

    def __init__(self, error_id, message, fix=None, job=None):
        if error_id not in _IGNITE_OFFICIAL_ERRORS:
            raise AssertionError(f"undeclared Ignite official error id {error_id}")
        dc.SilaError.__init__(self, message, error_id=error_id, fix=fix)
        self.job = job


class NanoAssemblr(Station):
    KEY = "ignite"
    DEFAULT_ID = "ignite"
    CHEM_ID = "CHEM-060"
    LABEL = "Cytiva NanoAssemblr Ignite"
    POSITIONS = ("aqueous", "organic", "dilution", "collection")
    FORMATS = ("ignite_syringe", "ignite_tube")
    FIDELITY = {"note": "水相与脂质乙醇相在一次性微流控芯片中混合。体积、废液和稀释按配方守恒；粒径、PDI 和包封率随参数的方向来自文献，数值为合成。本机不测粒径。",
                "source": "https://www.cytivalifesciences.com/en/us/shop/lipid-nanoparticle-formulation/nanoassemblr-ignite"}
    SETTINGS = {
        "total_flow_rate": _s("number", "combined flow of both phases through the cartridge", unit="mL/min",
                              minimum=0.1, exclusive_maximum=20.0, default=12.0, evidence="spec", source=IGNITE_SOURCE,
                              affects="混合速度：越快粒径越小、PDI 越低"),
        "flow_rate_ratio": _s("number", "aqueous to organic flow ratio", unit="1", minimum=1.0, maximum=10.0,
                              default=3.0, evidence="spec", source=IGNITE_SOURCE, affects="粒径、乙醇比例"),
        "total_volume": _s("number", "total formulation volume of both phases (before dilution)", unit="mL",
                           minimum=1.0, maximum=20.0, default=2.0, evidence="spec", source=IGNITE_SOURCE,
                           affects="消耗的两相体积"),
        "start_waste_volume": _s("number", "volume sent to waste at the start", unit="mL", minimum=0.0, maximum=20.0,
                                 default=0.35, evidence="assumption", source=IGNITE_SOURCE + " (default of this project)",
                                 affects="收集体积"),
        "end_waste_volume": _s("number", "volume sent to waste at the end", unit="mL", minimum=0.0, maximum=20.0,
                               default=0.05, evidence="assumption", source=IGNITE_SOURCE + " (default of this project)",
                               affects="收集体积"),
        "dilution_ratio": _s("number", "in-line dilution with buffer from the dilution syringe, per volume of product",
                             unit="1", minimum=0.0, maximum=10.0, default=0.0, evidence="spec", source=IGNITE_SOURCE,
                             affects="产品乙醇比例和体积"),
    }
    COMMANDS = {"start_run": {"arguments": {}, "description": "prime the cartridge and pump both phases through it "
                                            "at the recipe flows; collect the product after the start waste"}}
    OFFICIAL_OPS_IMMEDIATE = {
        "open_lid": {"arguments": {}, "allow_faulted": True,
                     "description": "open the Ignite top lid for cartridge, syringe and tube access"},
        "close_lid": {"arguments": {}, "allow_faulted": True,
                      "description": "close and interlock the Ignite top lid before running"},
        "load_cartridge": {
            "arguments": {
                "cartridge_id": spec("string", "disposable microfluidic mixing cartridge barcode"),
                "cartridge_type": spec("string", "cartridge model", enum=["NxGen", "NxGen500"],
                                       default="NxGen", required=False),
            },
            "description": "install a fresh single-use microfluidic mixing cartridge with the lid open",
        },
        "eject_cartridge": {"arguments": {}, "allow_faulted": True,
                            "description": "eject the installed cartridge with the lid open"},
        "verify_cartridge": {"arguments": {},
                             "description": "scan barcode, seating and FRR/TFR compatibility with the lid closed"},
    }
    OFFICIAL_OPS_COMMANDS = {
        "prime_lines": {
            "arguments": {
                "volume_ml": spec("number", "combined fluidic line priming volume sent to waste", unit="mL",
                                  minimum=0.1, maximum=1.0, default=0.3, required=False),
            },
            "description": "prime aqueous and organic syringe lines through the cartridge to displace air",
        },
        "purge_bubbles": {
            "arguments": {
                "volume_ml": spec("number", "microchannel bubble purge volume sent to waste", unit="mL",
                                  minimum=0.1, maximum=1.0, default=0.25, required=False),
            },
            "description": "purge residual microbubbles from the cartridge mixing channels before formulation",
        },
    }
    RESULTS = {
        "aqueous_volume_ml": "aqueous phase dispensed (mL)",
        "organic_volume_ml": "organic phase dispensed (mL)",
        "dilution_volume_ml": "dilution buffer added to the collected product (mL)",
        "waste_volume_ml": "start and end waste (mL)",
        "collected_volume_ml": "product volume in the collection tube (mL)",
        "ethanol_percent": "ethanol in the collected product (% v/v)",
        "duration_s": "run time (s)",
    }
    MANUAL = {
        "purpose": "Reproducible formulation of lipid nanoparticles by microfluidic mixing of a lipid solution in "
                   "ethanol with an aqueous cargo solution.",
        "principle": "Both phases meet in a disposable mixing cartridge; fast mixing at a high total flow rate and a "
                     "high aqueous fraction gives smaller, more uniform particles, and the ionisable lipid to cargo "
                     "charge ratio sets the encapsulation. The first and last part of the stream go to waste. The "
                     "instrument reports volumes only; measure size, PDI and encapsulation with a separate assay.",
        "operation": "Load the aqueous syringe, the organic syringe, optionally the dilution syringe and an empty "
                     "collection tube, set the recipe and start_run.",
        "preconditions": ["aqueous and organic syringes holding the recipe volumes", "a collection tube with room "
                          "for the product", "a dilution syringe if dilution_ratio is above 0",
                          "start and end waste smaller than the total volume"],
    }

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        self._lid_open = False
        self._cartridge_loaded = False
        self._cartridge_id = None
        self._cartridge_type = None
        self._cartridge_used = False
        self._cartridge_verified = False
        self._lines_primed = False
        self._primed_volume_ml = 0.0
        self._bubbles_purged = False
        self._purged_volume_ml = 0.0
        ops_rng = Random(f"{cell.seed}:{device_id}:official_ops")
        self._unprimed_size_mult = ops_rng.uniform(*IGNITE_OFFICIAL_OPS_EVIDENCE["ignite.official_ops.unprimed_size_mult"]["range"])
        self._air_slug_pdi_penalty = ops_rng.uniform(*IGNITE_OFFICIAL_OPS_EVIDENCE["ignite.official_ops.air_slug_pdi_penalty"]["range"])
        self._unprimed_ee_factor = ops_rng.uniform(*IGNITE_OFFICIAL_OPS_EVIDENCE["ignite.official_ops.unprimed_ee_factor"]["range"])
        self._bubble_size_mult = ops_rng.uniform(*IGNITE_OFFICIAL_OPS_EVIDENCE["ignite.official_ops.bubble_size_mult"]["range"])
        self._bubble_pdi_penalty = ops_rng.uniform(*IGNITE_OFFICIAL_OPS_EVIDENCE["ignite.official_ops.bubble_pdi_penalty"]["range"])
        self._bubble_ee_factor = ops_rng.uniform(*IGNITE_OFFICIAL_OPS_EVIDENCE["ignite.official_ops.bubble_ee_factor"]["range"])

    def can_cancel(self):
        return bool(self.official_ops)

    def extra_state(self):
        if not self.official_ops:
            return {}
        return {
            "lid_open": self._lid_open,
            "cartridge_loaded": self._cartridge_loaded,
            "cartridge_id": self._cartridge_id,
            "cartridge_type": self._cartridge_type,
            "cartridge_used": self._cartridge_used,
            "cartridge_verified": self._cartridge_verified,
            "lines_primed": self._lines_primed,
            "primed_volume_ml": round(self._primed_volume_ml, 4),
            "bubbles_purged": self._bubbles_purged,
            "purged_volume_ml": round(self._purged_volume_ml, 4),
        }

    def hidden(self):
        out = super().hidden()
        if self.official_ops:
            out["official_ops"] = {
                "unprimed_size_mult": round(self._unprimed_size_mult, 4),
                "air_slug_pdi_penalty": round(self._air_slug_pdi_penalty, 4),
                "unprimed_ee_factor": round(self._unprimed_ee_factor, 4),
                "bubble_size_mult": round(self._bubble_size_mult, 4),
                "bubble_pdi_penalty": round(self._bubble_pdi_penalty, 4),
                "bubble_ee_factor": round(self._bubble_ee_factor, 4),
            }
        return out

    def accept(self, position, container):
        if self.official_ops and not self._lid_open:
            raise _IgniteOfficialError("DoorClosed", f"{self.device_id} lid is closed; cannot load {position}",
                                       "call open_lid first")
        super().accept(position, container)
        if self.official_ops and position in ("aqueous", "organic"):
            self._lines_primed = False
            self._primed_volume_ml = 0.0
            self._bubbles_purged = False
            self._purged_volume_ml = 0.0

    def release(self, position):
        if self.official_ops and not self._lid_open:
            raise _IgniteOfficialError("DoorClosed", f"{self.device_id} lid is closed; cannot unload {position}",
                                       "call open_lid first")
        cid = super().release(position)
        if self.official_ops and position in ("aqueous", "organic"):
            self._lines_primed = False
            self._primed_volume_ml = 0.0
            self._bubbles_purged = False
            self._purged_volume_ml = 0.0
        return cid

    def run_immediate(self, verb, args):
        if verb == "open_lid":
            self._lid_open = True
            return {"lid_open": True}
        if verb == "close_lid":
            self._lid_open = False
            return {"lid_open": False}
        if verb == "load_cartridge":
            if not self._lid_open:
                raise _IgniteOfficialError("DoorClosed", "lid must be open to install a cartridge", "call open_lid first")
            if self._cartridge_loaded:
                raise StationError("PositionOccupied", f"cartridge {self._cartridge_id!r} is already installed",
                                   "call eject_cartridge first")
            cid = str(args["cartridge_id"]).strip()
            if not cid:
                raise dc.ValidationError("cartridge_id", "cartridge_id must be non-empty", "pass a cartridge barcode")
            self._cartridge_loaded = True
            self._cartridge_id = cid
            self._cartridge_type = args["cartridge_type"]
            self._cartridge_used = False
            self._cartridge_verified = False
            self._lines_primed = False
            self._primed_volume_ml = 0.0
            self._bubbles_purged = False
            self._purged_volume_ml = 0.0
            return {"cartridge_loaded": True, "cartridge_id": cid, "cartridge_type": self._cartridge_type}
        if verb == "eject_cartridge":
            if not self._lid_open:
                raise _IgniteOfficialError("DoorClosed", "lid must be open to eject the cartridge", "call open_lid first")
            if not self._cartridge_loaded:
                raise _IgniteOfficialError("CartridgeMissing", "no cartridge is installed", "nothing to eject")
            ejected = self._cartridge_id
            self._cartridge_loaded = False
            self._cartridge_id = None
            self._cartridge_type = None
            self._cartridge_used = False
            self._cartridge_verified = False
            self._lines_primed = False
            self._primed_volume_ml = 0.0
            self._bubbles_purged = False
            self._purged_volume_ml = 0.0
            return {"cartridge_loaded": False, "ejected_cartridge_id": ejected}
        if verb == "verify_cartridge":
            if self._lid_open:
                raise _IgniteOfficialError("AccessOpen", "lid is open; cannot verify cartridge", "call close_lid first")
            if not self._cartridge_loaded:
                raise _IgniteOfficialError("CartridgeMissing", "no cartridge installed", "load_cartridge first")
            if self._cartridge_used:
                raise _IgniteOfficialError("CartridgeAlreadyUsed", f"cartridge {self._cartridge_id!r} is spent",
                                           "open_lid, eject_cartridge and load a fresh cartridge")
            resolved = self.resolve_settings({})
            self._cartridge_verified = True
            return {"cartridge_id": self._cartridge_id, "cartridge_type": self._cartridge_type,
                    "cartridge_verified": True, "total_flow_rate_ml_min": resolved["total_flow_rate"],
                    "flow_rate_ratio": resolved["flow_rate_ratio"]}
        raise NotImplementedError(verb)

    def check_settings(self, settings):
        if settings["start_waste_volume"] + settings["end_waste_volume"] >= settings["total_volume"]:
            raise dc.ValidationError("start_waste_volume", "start and end waste must be smaller than the total volume",
                                     "lower the waste volumes or raise total_volume")

    def plan(self, verb, args, settings):
        if self.official_ops:
            if self._lid_open:
                raise _IgniteOfficialError("AccessOpen", f"{self.device_id} lid is open",
                                           f"call close_lid before {verb}")
            if not self._cartridge_loaded:
                raise _IgniteOfficialError("CartridgeMissing", "no cartridge installed",
                                           "open_lid and call load_cartridge")
            if self._cartridge_used:
                raise _IgniteOfficialError("CartridgeAlreadyUsed", f"cartridge {self._cartridge_id!r} was already used",
                                           "open_lid, eject_cartridge and load a fresh cartridge")
        if verb in ("prime_lines", "purge_bubbles"):
            aqueous, organic = self.container("aqueous"), self.container("organic")
            vol_ml = float(args["volume_ml"])
            ratio = settings["flow_rate_ratio"]
            need_aq = vol_ml * ratio / (1.0 + ratio) * 1000.0
            need_org = vol_ml / (1.0 + ratio) * 1000.0
            if aqueous.well.volume_ul < need_aq - 1e-6 or organic.well.volume_ul < need_org - 1e-6:
                raise StationError("InsufficientSample",
                                   f"{verb} needs {need_aq / 1000:.3f} mL aqueous and {need_org / 1000:.3f} mL organic",
                                   "refill syringes or lower volume_ml")
            return {"kind": verb, "containers": [aqueous.id, organic.id],
                    "duration_s": round(vol_ml / 0.05, 6), "need_prep": (vol_ml, need_aq, need_org)}
        if self.official_ops and not self._cartridge_verified:
            raise _IgniteOfficialError("CartridgeNotVerified", "cartridge has not been verified",
                                       "call verify_cartridge with the lid closed before start_run")
        aqueous, organic, collection = (self.container(p) for p in ("aqueous", "organic", "collection"))
        ratio = settings["flow_rate_ratio"]
        need_aq = settings["total_volume"] * ratio / (1 + ratio) * 1000.0
        need_org = settings["total_volume"] / (1 + ratio) * 1000.0
        if aqueous.well.volume_ul < need_aq or organic.well.volume_ul < need_org:
            raise StationError("InsufficientSample", f"the recipe needs {need_aq / 1000:.3f} mL aqueous and "
                               f"{need_org / 1000:.3f} mL organic phase", "refill the syringes or lower total_volume")
        collected = (settings["total_volume"] - settings["start_waste_volume"] - settings["end_waste_volume"]) * 1000.0
        dilution_ul = collected * settings["dilution_ratio"]
        containers = [aqueous.id, organic.id, collection.id]
        if dilution_ul:
            dilution = self.container("dilution")
            if dilution.well.volume_ul < dilution_ul:
                raise StationError("InsufficientSample", "the dilution syringe holds too little buffer", "refill it")
            containers.append(dilution.id)
        if collection.well.volume_ul + collected + dilution_ul > CONTAINER_FORMATS["ignite_tube"][1]:
            raise StationError("CapacityExceeded", "the product does not fit in the collection tube", "use a 50 mL tube")
        return {"containers": containers, "duration_s": 60.0 + settings["total_volume"] / settings["total_flow_rate"] * 60.0,
                "need": (need_aq, need_org, collected, dilution_ul)}

    def _finish_prep(self, job_id, plan, elapsed_s, error):
        kind = plan["kind"]
        vol_ml, need_aq, need_org = plan["need_prep"]
        dur = plan["duration_s"]
        used = max(0.0, min(dur, elapsed_s))
        frac = (used / dur) if dur > 0 else 0.0
        aq_ul, org_ul = need_aq * frac, need_org * frac
        aqueous, organic = self.container("aqueous"), self.container("organic")
        if aq_ul > 0 or org_ul > 0:
            aq_kept, aq_taken = sample_state.split(aqueous.well.components, aq_ul / aqueous.well.volume_ul) if aqueous.well.volume_ul > 0 else (aqueous.well.components, sample_state.EMPTY)
            org_kept, org_taken = sample_state.split(organic.well.components, org_ul / organic.well.volume_ul) if organic.well.volume_ul > 0 else (organic.well.components, sample_state.EMPTY)
            aqueous.well = replace(aqueous.well, volume_ul=aqueous.well.volume_ul - aq_ul, components=aq_kept)
            organic.well = replace(organic.well, volume_ul=organic.well.volume_ul - org_ul, components=org_kept)
            self.cell.to_waste(aqueous.id, Well(aq_ul + org_ul, 0.0, components=sample_state.combine(aq_taken, org_taken)))
        done_ml = vol_ml * frac
        if kind == "prime_lines":
            self._primed_volume_ml += done_ml
            ready = self._primed_volume_ml >= IGNITE_OFFICIAL_OPS_EVIDENCE["ignite.official_ops.min_prime_ml"]["value"] - 1e-9
            self._lines_primed = self._lines_primed or ready
            return None if error else {"lines_primed": self._lines_primed,
                                       "primed_volume_ml": round(self._primed_volume_ml, 4),
                                       "elapsed_s": round(used, 3)}
        self._purged_volume_ml += done_ml
        ready = self._purged_volume_ml >= IGNITE_OFFICIAL_OPS_EVIDENCE["ignite.official_ops.min_purge_ml"]["value"] - 1e-9
        self._bubbles_purged = self._bubbles_purged or ready
        return None if error else {"bubbles_purged": self._bubbles_purged,
                                   "purged_volume_ml": round(self._purged_volume_ml, 4),
                                   "elapsed_s": round(used, 3)}

    def finish(self, job_id, elapsed_s, error):
        plan = self._hidden[job_id]["plan"]
        if "kind" in plan:
            return self._finish_prep(job_id, plan, elapsed_s, error)
        settings = self.jobs[job_id]["parameters"]["settings"]
        need_aq, need_org, collected, dilution_ul = plan["need"]
        cancelled = self.official_ops and (not error) and (elapsed_s < plan["duration_s"] - 1e-6)
        if cancelled:
            fraction = max(0.0, min(1.0, elapsed_s / plan["duration_s"])) if plan["duration_s"] > 0 else 0.0
        else:
            fraction = 1.0 if not error else max(0.0, min(1.0, (elapsed_s - 60.0) / (
                settings["total_volume"] / settings["total_flow_rate"] * 60.0)))
        aqueous, organic, collection = (self.container(p) for p in ("aqueous", "organic", "collection"))
        sources = self._lineage_sources(job_id, dilution_ul)
        aq_kept, aq_taken = sample_state.split(aqueous.well.components, need_aq * fraction / aqueous.well.volume_ul) if fraction > 0 else (aqueous.well.components, sample_state.EMPTY)
        org_kept, org_taken = sample_state.split(organic.well.components, need_org * fraction / organic.well.volume_ul) if fraction > 0 else (organic.well.components, sample_state.EMPTY)
        aqueous.well = replace(aqueous.well, volume_ul=aqueous.well.volume_ul - need_aq * fraction, components=aq_kept)
        organic.well = replace(organic.well, volume_ul=organic.well.volume_ul - need_org * fraction, components=org_kept)
        total_ul = (need_aq + need_org) * fraction
        mixed = sample_state.combine(aq_taken, org_taken)
        if self.official_ops and fraction > 0:
            self._cartridge_used = True
        if error or cancelled or total_ul <= 0:
            if total_ul > 0:
                self.cell.to_waste(collection.id, Well(total_ul, 0.0, components=mixed))
            self._lineage_formulation(job_id, sources, need_aq * fraction, need_org * fraction)
            if error:
                return None
            return {"aqueous_volume_ml": round(need_aq * fraction / 1000.0, 4),
                    "organic_volume_ml": round(need_org * fraction / 1000.0, 4),
                    "dilution_volume_ml": 0.0,
                    "waste_volume_ml": round(total_ul / 1000.0, 4),
                    "collected_volume_ml": 0.0,
                    "ethanol_percent": 0.0,
                    "duration_s": round(elapsed_s, 3)}
        lipid_mg = sample_state.amounts(Well(1.0, 0.0, components=mixed)).get(LIPID, 0.0)
        cargo_mg = sum(item.amount for name, item in mixed.items() if name in (CARGO, CARGO_IN))
        tfr, frr = settings["total_flow_rate"], settings["flow_rate_ratio"]
        lipid_mg_ml = lipid_mg / (need_org / 1000.0) if need_org else 0.0
        size = IGNITE_SIZE["d_ref_nm"] * (tfr / 12.0) ** -IGNITE_SIZE["tfr_exponent"] * (frr / 3.0) ** -IGNITE_SIZE[
            "frr_exponent"] * max(lipid_mg_ml / 10.0, 0.05) ** IGNITE_SIZE["lipid_exponent"]
        size *= exp(self.noise(IGNITE_SIZE["batch_cv"]))
        pdi = IGNITE_PDI["floor"] + IGNITE_PDI["slow_mixing"] * exp(-tfr / IGNITE_PDI["tfr_scale"]) + \
            IGNITE_PDI["frr_term"] * 3.0 / frr
        np_ratio = lipid_mg * IGNITE_EE["amine_umol_mg"] / (cargo_mg * IGNITE_EE["phosphate_umol_mg"]) if cargo_mg else 0.0
        efficiency = IGNITE_EE["maximum"] * (1 - exp(-np_ratio / IGNITE_EE["np_scale"])) if cargo_mg else 0.0
        if self.official_ops:
            if not self._lines_primed:
                size *= self._unprimed_size_mult
                pdi += self._air_slug_pdi_penalty
                efficiency *= self._unprimed_ee_factor
            if not self._bubbles_purged:
                size *= self._bubble_size_mult
                pdi += self._bubble_pdi_penalty
                efficiency *= self._bubble_ee_factor
            if settings["start_waste_volume"] < IGNITE_OFFICIAL_OPS_EVIDENCE["ignite.official_ops.min_start_waste_ml"]["value"]:
                size *= 1.15
                pdi += 0.10
            self._hidden[job_id]["truth"] = {
                "z_average_nm": round(size, 3),
                "pdi": round(min(1.0, pdi), 4),
                "encapsulation_efficiency": round(efficiency, 4),
                "np_ratio": round(np_ratio, 4),
                "lines_primed": self._lines_primed,
                "bubbles_purged": self._bubbles_purged,
            }
        parts = dict(mixed)
        if LIPID in parts:
            parts[LIPID] = replace(parts[LIPID], properties=sample_state.FrozenMap(
                dict(parts[LIPID].properties) | {"z_average_nm": round(size, 3), "pdi": round(min(1.0, pdi), 4)}))
        if cargo_mg:
            parts.pop(CARGO, None)
            parts.pop(CARGO_IN, None)
            parts[CARGO] = sample_state.state(CARGO, cargo_mg * (1 - efficiency))
            parts[CARGO_IN] = sample_state.state(CARGO_IN, cargo_mg * efficiency)
        product = sample_state.components(parts)
        keep_fraction = collected / total_ul
        waste, kept = sample_state.split(product, keep_fraction)
        self.cell.to_waste(collection.id, Well(total_ul - collected, 0.0, components=waste))
        out = dict(kept)
        if dilution_ul:
            dilution = self.container("dilution")
            d_kept, d_taken = sample_state.split(dilution.well.components, dilution_ul / dilution.well.volume_ul)
            dilution.well = replace(dilution.well, volume_ul=dilution.well.volume_ul - dilution_ul, components=d_kept)
            out = dict(sample_state.combine(out, d_taken))
        merged = sample_state.combine(collection.well.components, out)
        collection.well = replace(collection.well, volume_ul=collection.well.volume_ul + collected + dilution_ul,
                                  components=merged)
        self._lineage_formulation(job_id, sources, need_aq, need_org, collected=collected, dilution_ul=dilution_ul)
        ethanol = collection.well.amount(ETHANOL)
        return {"aqueous_volume_ml": round(need_aq / 1000.0, 4), "organic_volume_ml": round(need_org / 1000.0, 4),
                "dilution_volume_ml": round(dilution_ul / 1000.0, 4),
                "waste_volume_ml": round((total_ul - collected) / 1000.0, 4),
                "collected_volume_ml": round((collected + dilution_ul) / 1000.0, 4),
                "ethanol_percent": round(ethanol / collection.well.volume_ul * 100.0, 3),
                "duration_s": round(elapsed_s, 3)}


    # ------------------------------------------------------------- lineage hooks (simulator/lineage.py)
    def _lineage_sources(self, job_id, dilution_ul):
        """Lineage nodes and volumes of the loaded syringes and the collection tube before the run moves liquid;
        None without a log."""
        log = lineage.active(self.cell)
        if log is None:
            return None
        started = self.jobs[job_id]["started_s"]
        ports = ("aqueous", "organic", "collection") + (("dilution",) if dilution_ul else ())
        sources = {}
        for port in ports:
            container = self.container(port)
            if port == "collection" and container.well.volume_ul <= 0:
                continue
            node = self.cell._lineage_held(log, container.id, time_s=started)
            container.well = lineage.tag(container.well, node)
            sources[port] = (node, container.well.volume_ul)
        return sources

    def _lineage_formulation(self, job_id, sources, aqueous_ul, organic_ul, *, collected=None, dilution_ul=0.0):
        """A completed run mixes the phases into the collection tube (transform; the start and end waste is an
        evaluator-only waste node). A failed run sends what it drew to waste (consume)."""
        log = lineage.active(self.cell)
        if log is None or sources is None:
            return
        job = self.jobs[job_id]
        drawn = [(sources[port][0], volume) for port, volume in (("aqueous", aqueous_ul), ("organic", organic_ul))
                 if volume > 0]
        if collected is None:
            if drawn:
                total = sum(volume for _, volume in drawn)
                log.record("consume", instrument=self.device_id, time_s=job["started_s"], inputs=drawn, loss_ul=total,
                           params={"to": "waste"})
            return
        inputs = list(drawn)
        if dilution_ul:
            inputs.append((sources["dilution"][0], dilution_ul))
        if "collection" in sources:
            inputs.insert(0, sources["collection"])
        collection = self.container("collection")
        product = log.new_node([node for node, _ in inputs], label=lineage_label(collection.label))
        waste = log.new_node([node for node, _ in drawn], visible=False)
        waste_ul = aqueous_ul + organic_ul - collected
        outputs = [(product, (collection.id, "A1"), collection.well.volume_ul), (waste, "waste", waste_ul)]
        log.record("transform", instrument=self.device_id, time_s=job["started_s"], inputs=inputs, outputs=outputs,
                   params=self._lineage_params(job),
                   loss_ul=sum(volume for _, volume in inputs) - collection.well.volume_ul - waste_ul)
        collection.well = lineage.tag(collection.well, product)
