"""Estimate an inert dye concentration from simulated microplate absorbance."""

from math import ceil, isfinite
from random import Random
from statistics import mean
import tomllib

from labdojo.paths import ROOT
from labdojo.simulator.absorbance_reader import AbsorbanceReader, Plate, Well


WELLS = ("A1", "A2", "A3")
STANDARD_MM = 0.08
TOLERANCE_MM = 0.008
VOLUME_UL = 160.0


def start(seed, parameters):
    rng = Random(seed)
    return {
        "seed": seed,
        "concentration_mM": rng.uniform(0.025, 0.12),
        "gain": rng.uniform(0.8, 1.2),
        "history": [],
    }


def _reader(state):
    with (ROOT / "instrument_assets.toml").open("rb") as stream:
        asset = tomllib.load(stream)["instruments"]["absorbance_reader"]
    concentrations = (0.0, STANDARD_MM, state["concentration_mM"])
    plate = Plate(
        id="color-plate",
        format="microplate_96",
        well_area_mm2=32.0,
        well_capacity_ul=200.0,
        extinction_per_mM_cm={"450": 20.0},
        wells={
            well: Well(volume_ul=VOLUME_UL, dye_nmol=VOLUME_UL * concentration)
            for well, concentration in zip(WELLS, concentrations)
        },
    )
    reader = AbsorbanceReader(
        asset, {"id": "color-reader"}, plate,
        seed=state["seed"], gain=state["gain"],
    )
    reader.open_tray()
    reader.load_plate(plate.id)
    reader.close_tray()
    return reader


def _read(reader, wells):
    job = reader.start_read(450, wells)
    pending = reader.read_result(job)
    reader.advance_to(pending["expected_finish_s"])
    return reader.read_result(job)


def step(state, action):
    if not isinstance(action, dict) or set(action) != {"command", "wells"}:
        raise ValueError("Expected command and wells")
    wells = action["wells"]
    if (
        action["command"] != "read_absorbance"
        or not isinstance(wells, list)
        or not wells
        or any(not isinstance(well, str) or well not in WELLS for well in wells)
        or len(wells) != len(set(wells))
    ):
        raise ValueError("Expected read_absorbance with unique wells A1, A2, A3")

    # Replay the accepted jobs to restore the reader clock and noise stream.
    reader = _reader(state)
    for previous in state["history"]:
        _read(reader, previous)
    observation = _read(reader, wells)
    next_state = {**state, "history": state["history"] + [list(wells)]}
    time_s = ceil(observation["finished_s"] - observation["started_s"])
    return next_state, observation, {"reads": len(wells), "time_s": time_s}


def _measurements(events):
    values = {well: [] for well in WELLS}
    for event in events:
        observation = event["observation"]
        if observation["status"] == "completed" and observation["wavelength_nm"] == 450:
            for row in observation["measurements"]:
                if row["status"] == "ok":
                    values[row["well"]].append(row["absorbance_od"])
    return values


def grade(state, events, answer):
    if not isinstance(answer, dict) or set(answer) != {"concentration_mM"}:
        return {"passed": False, "score": 0.0, "details": {"reason": "invalid_answer"}}
    prediction = answer["concentration_mM"]
    if type(prediction) not in (float, int) or not 0 <= prediction <= 1 or not isfinite(prediction):
        return {"passed": False, "score": 0.0, "details": {"reason": "invalid_answer"}}
    evidence = all(_measurements(events).values())
    error = abs(prediction - state["concentration_mM"])
    passed = evidence and error <= TOLERANCE_MM
    return {
        "passed": passed,
        "score": float(passed),
        "details": {
            "evidence_complete": evidence,
            "absolute_error_mM": error,
        },
    }


def reference(view):
    values = _measurements(view["events"])
    if any(len(values[well]) < 2 for well in WELLS):
        return {"action": {"command": "read_absorbance", "wells": list(WELLS)}}
    blank, standard, unknown = (mean(values[well]) for well in WELLS)
    prediction = STANDARD_MM * (unknown - blank) / (standard - blank)
    return {"submit": {"concentration_mM": prediction}}
