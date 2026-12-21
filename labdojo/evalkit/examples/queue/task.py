"""Two empty carriers in a synthetic, serial workcell."""

from random import Random

CARRIERS = ("C1", "C2")
STATIONS = ("S1", "S2")


def start(seed, parameters):
    required = {"inspect_time_s", "calibrate_time_s", "base_s1_s", "base_s2_s",
                "drift_penalty_s", "deadline_margin_s"}
    if set(parameters) != required or any(type(v) is not int or v < 1 for v in parameters.values()):
        raise ValueError("supply positive integer durations and margin")
    rng = Random(seed)
    first = rng.choice(CARRIERS)
    drift = rng.choice([False, True])
    times = {c: {"S1": parameters["base_s1_s"] + rng.choice([0, 2, 4]),
                 "S2": parameters["base_s2_s"]} for c in CARRIERS}
    cutoff = parameters["inspect_time_s"] + parameters["deadline_margin_s"]
    if drift:
        cutoff += parameters["calibrate_time_s"]
    deadlines = {}
    for carrier in sorted(CARRIERS, key=lambda c: c != first):
        cutoff += sum(times[carrier].values())
        deadlines[carrier] = cutoff
    return {"parameters": parameters, "clock": 0, "times": times, "deadlines": deadlines,
            "drift": drift, "calibrated": False, "progress": dict.fromkeys(CARRIERS, 0),
            "order": [], "finishes": {}}


def step(state, action):
    # The host gives step a disposable copy and commits it only if the cost fits.
    p = state["parameters"]
    start_time = state["clock"]
    drifted = state["drift"] and not state["calibrated"]
    if action == {"type": "inspect"}:
        duration = p["inspect_time_s"]
        observation = {"s2_status": "drifted" if drifted else "ready",
                       "durations_s": state["times"], "deadlines_s": state["deadlines"]}
    elif action == {"type": "calibrate", "station": "S2"}:
        if state["calibrated"] or state["order"]:
            raise ValueError("calibration is allowed once before using S2")
        duration = p["calibrate_time_s"]
        state["calibrated"] = True
        observation = {"s2_status": "ready"}
    elif action.get("type") == "run" and set(action) == {"type", "carrier", "station"}:
        carrier, station = action["carrier"], action["station"]
        if carrier not in CARRIERS or station not in STATIONS:
            raise ValueError("unknown carrier or station")
        if state["progress"][carrier] != STATIONS.index(station):
            raise ValueError("wrong station order")
        duration = state["times"][carrier][station]
        if station == "S2":
            if drifted:
                duration += p["drift_penalty_s"]
            state["finishes"][carrier] = start_time + duration
            state["order"].append(carrier)
        state["progress"][carrier] += 1
        observation = {"carrier": carrier, "station": station}
    else:
        raise ValueError("invalid command")
    state["clock"] += duration
    observation.update(event=action["type"], finished_at_s=state["clock"])
    cost = {"time_s": duration, "reads": int(action["type"] == "inspect")}
    return state, observation, cost


def grade(state, events, answer):
    evidence = bool(events) and events[0]["action"] == {"type": "inspect"}
    complete = len(state["finishes"]) == 2
    expected = {"order": state["order"], "calibrated_s2": state["calibrated"],
                "finish_times_s": state["finishes"]}
    checks = {
        "complete": complete,
        "on_time": complete and all(state["finishes"][c] <= state["deadlines"][c] for c in CARRIERS),
        "calibration": state["calibrated"] == state["drift"],
        "answer": complete and answer == expected and type(answer["calibrated_s2"]) is bool
                  and all(type(t) is int for t in answer["finish_times_s"].values()),
    }
    return {"passed": evidence and all(checks.values()),
            "score": sum(checks.values()) / len(checks) if evidence else 0,
            "details": {"inspected_first": evidence, **checks}}


def reference(view):
    events = view["events"]
    if not events:
        return {"action": {"type": "inspect"}}
    plan = events[0]["observation"]
    calibrate = plan["s2_status"] == "drifted"
    if calibrate and len(events) == 1:
        return {"action": {"type": "calibrate", "station": "S2"}}
    order = sorted(CARRIERS, key=plan["deadlines_s"].get)
    jobs = [(c, station) for c in order for station in STATIONS]
    done = [e["observation"] for e in events if e["action"]["type"] == "run"]
    if len(done) < len(jobs):
        carrier, station = jobs[len(done)]
        return {"action": {"type": "run", "carrier": carrier, "station": station}}
    finishes = {r["carrier"]: r["finished_at_s"] for r in done if r["station"] == "S2"}
    return {"submit": {"order": order, "calibrated_s2": calibrate, "finish_times_s": finishes}}
