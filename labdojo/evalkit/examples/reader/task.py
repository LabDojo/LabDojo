"""Two fixed absorbance reads on the same dye workcell as Calibrate."""

from math import ulp
from random import Random
from statistics import mean

from labdojo.calibration.reader_profile import ReaderProfile
from labdojo.simulator.run_workcell import Workcell, load_workcell


def _workcell(state):
    profile = state.get("profile")
    build = ReaderProfile.parse(profile).build if profile is not None else Workcell

    def factory(catalog, layout, workflow):
        # load_workcell reads a fresh workflow. Keep the same seeded plate in both arms.
        workflow["seed"] = state["seed"]
        workflow["stocks"]["dye"]["dye_mM"] = Random(state["seed"]).uniform(0.04, 0.12)
        return build(catalog, layout, workflow)

    return load_workcell(workcell_factory=factory)


def start(seed, parameters):
    return {"seed": seed, "completed": 0}


def start_with_profile(seed, parameters, profile):
    state = {**start(seed, parameters), "profile": profile.as_dict()}
    _workcell(state)  # Check the real layout, instance, timing mode and baseline before opening.
    return state


def step(state, action):
    if action != {"command": "read_absorbance"} or state["completed"] >= 2:
        raise ValueError("expected one of two fixed reads")
    cell = _workcell(state)
    # Restore the prepared plate and all accepted reads on the simulator's shared clock.
    index, = (i for i, spec in enumerate(cell.steps) if spec["action"] == "read_absorbance")
    prepare, read = cell.steps[:index], cell.steps[index]
    count = state["completed"] + 1
    jobs = [job for _, job in cell.execute_steps(prepare + [read] * count)
            if job and job["status"] == "completed"]
    if len(jobs) != count:
        raise RuntimeError("dye workcell did not complete the requested reads")
    job = jobs[-1]
    # Check the observed interval, then charge the exact fixed duration used by Sim.
    # Subtracting floating-point timestamps can otherwise change a budget decision.
    elapsed = job["finished_s"] - job["started_s"]
    duration = cell.readers["reader"].read_seconds(job["wells"])
    if abs(elapsed - duration) > ulp(job["finished_s"]):
        raise RuntimeError("fixed job duration differs from the simulated read")
    return {**state, "completed": count}, job, {"reads": len(job["measurements"]), "time_s": duration}


def _net(events):
    def net(job):
        values = {m["well"]: m["absorbance_od"] for m in job["measurements"]}
        return values["A3"] - values["A1"]

    return mean(net(event["observation"]) for event in events)


def grade(state, events, answer):
    complete = len(events) == 2
    passed = (complete and answer.keys() == {"net_od"} and type(answer["net_od"]) in (int, float)
              and 0 <= answer["net_od"] <= 10 and abs(answer["net_od"] - _net(events)) <= 0.0001)
    return {"passed": passed, "score": int(passed), "details": {"evidence_complete": complete}}


def reference(view):
    if len(view["events"]) < 2:
        return {"action": {"command": "read_absorbance"}}
    return {"submit": {"net_od": _net(view["events"])}}
