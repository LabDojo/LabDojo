"""Synthetic parallel-route dispatch task for an empty carrier."""

from random import Random

ROUTES = ("A", "B")
FIELDS = ("wait_s", "service_s", "delay_s")


def _total_s(route_times):
    return route_times["wait_s"] + route_times["service_s"] + route_times["delay_s"]


def _best_route(routes):
    return "A" if _total_s(routes["A"]) < _total_s(routes["B"]) else "B"


def start(seed, parameters):
    if type(seed) is not int or seed < 0:
        raise ValueError("seed must be a nonnegative integer")
    if (
        not isinstance(parameters, dict)
        or set(parameters) != {"inspect_time_s"}
        or type(parameters["inspect_time_s"]) is not int
        or parameters["inspect_time_s"] < 1
    ):
        raise ValueError("parameters must supply a positive integer inspect_time_s")
    rng = Random(seed)
    while True:
        routes = {
            route: {
                "wait_s": rng.randint(0, 30),
                "service_s": rng.randint(5, 35),
                "delay_s": rng.randint(0, 30),
            }
            for route in ROUTES
        }
        if _total_s(routes["A"]) != _total_s(routes["B"]):
            break
    return {
        "inspect_time_s": parameters["inspect_time_s"],
        "routes": routes,
    }


def step(state, action):
    if type(action) is not dict or action != {"type": "inspect"}:
        raise ValueError("invalid action")
    observation = {
        "routes": {
            route: {field: state["routes"][route][field] for field in FIELDS}
            for route in ROUTES
        }
    }
    cost = {"reads": 1, "time_s": state["inspect_time_s"]}
    return state, observation, cost


def grade(state, events, answer):
    evidence = any(
        isinstance(event, dict)
        and event.get("action") == {"type": "inspect"}
        and isinstance(event.get("observation"), dict)
        and event["observation"].get("routes") == state["routes"]
        for event in events
    )
    route = answer.get("route") if type(answer) is dict else None
    format_ok = (
        type(answer) is dict
        and set(answer) == {"route"}
        and type(route) is str
        and route in ROUTES
    )
    totals = {name: _total_s(state["routes"][name]) for name in ROUTES}
    expected_route = _best_route(state["routes"])
    choice_ok = format_ok and route == expected_route
    passed = bool(evidence and format_ok and choice_ok)
    return {
        "passed": passed,
        "score": 1 if passed else 0,
        "details": {
            "evidence": evidence,
            "format_ok": format_ok,
            "choice_ok": choice_ok,
            "expected_route": expected_route,
            "totals_s": totals,
        },
    }


def reference(view):
    routes = None
    for event in reversed(view["events"]):
        if event.get("action") == {"type": "inspect"}:
            observation = event.get("observation")
            if isinstance(observation, dict) and isinstance(observation.get("routes"), dict):
                routes = observation["routes"]
                break
    if routes is None:
        return {"action": {"type": "inspect"}}
    return {"submit": {"route": _best_route(routes)}}
