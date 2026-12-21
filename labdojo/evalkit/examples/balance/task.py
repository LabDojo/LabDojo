"""A small editable task. No instrument access or external packages."""

from random import Random


def start(seed, parameters):
    mass = parameters["weight_mg"]
    if type(mass) is not int or mass < 2:
        raise ValueError("weight_mg must be an integer of at least two")
    return {"offset": Random(seed).choice([-1, 0, 1]), "mass": mass}


def step(state, action):
    if action != {"command": "weigh"}:
        raise ValueError("invalid command")
    return state, {"reading_mg": state["mass"] + state["offset"]}, {"reads": 1, "time_s": 2}


def grade(state, events, answer):
    evidence = bool(events)
    offset = answer.get("offset_mg")
    correct = set(answer) == {"offset_mg"} and type(offset) is int and offset == state["offset"]
    passed = evidence and correct
    return {"passed": passed, "score": int(passed), "details": {"evidence": evidence}}


def reference(view):
    if not view["events"]:
        return {"action": {"command": "weigh"}}
    reading = view["events"][0]["observation"]["reading_mg"]
    return {"submit": {"offset_mg": reading - view["parameters"]["weight_mg"]}}
