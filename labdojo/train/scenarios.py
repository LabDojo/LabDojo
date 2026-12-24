"""Scenario planning, leakage checks, and public-history teachers for dispatch."""

from collections.abc import Mapping, Sequence

from labdojo.evalkit.task import parse

from .adapters.dialogue import dispatch_spec
from .dispatch import FIELDS, INSPECT, ROUTES, _probe, dispatch_split

PARTITIONS = ("train", "validation")
DELAY_BOUNDARY = 26
SCRIPTED_TEACHERS = ("always_a", "service_only", "total_time", "repeat")


def plan_scenarios(train_size=32, validation_size=8, *, seed=17):
    """Build a reproducible dev-seed scenario plan via dispatch_split."""
    split = dispatch_split(train_size, validation_size, seed=seed)
    return {"train": list(split.train), "validation": list(split.validation)}


def validate_scenarios(plan):
    """Validate a dispatch scenario plan without mutating the input."""
    if not isinstance(plan, dict) or set(plan) != set(PARTITIONS):
        raise ValueError("scenario plan must be a dict with exact keys 'train' and 'validation'")
    seen_seeds = set()
    seen_observations = set()
    for partition in PARTITIONS:
        seeds = plan[partition]
        if type(seeds) is not list or not seeds:
            raise ValueError(f"{partition} partition must be a non-empty list of dev seeds")
        for candidate in seeds:
            dispatch_spec(candidate)
            if candidate in seen_seeds:
                raise ValueError(f"duplicate dispatch seed: {candidate}")
            seen_seeds.add(candidate)
            case = _probe(candidate)
            canonical_case = tuple(sorted(case))
            if canonical_case in seen_observations:
                raise ValueError(f"duplicate or A/B-swapped dispatch observation for seed {candidate}")
            seen_observations.add(canonical_case)
            held_out = max(route[2] for route in case) >= DELAY_BOUNDARY
            if partition == "train" and held_out:
                raise ValueError(f"train seed {candidate} violates the public delay boundary")
            if partition == "validation" and not held_out:
                raise ValueError(f"validation seed {candidate} violates the public delay boundary")


def _parse_routes(routes):
    if type(routes) is not dict or set(routes) != set(ROUTES):
        raise ValueError("inspect observation must contain routes 'A' and 'B'")
    parsed = {}
    for route in ROUTES:
        entry = routes[route]
        if type(entry) is not dict or set(entry) != set(FIELDS):
            raise ValueError(f"route {route} must contain exact fields {FIELDS}")
        timings = {}
        for field in FIELDS:
            value = entry[field]
            if type(value) is not int or value < 0:
                raise ValueError(f"route {route}.{field} must be a nonnegative integer")
            timings[field] = value
        parsed[route] = timings
    return parsed


def _public_observations(messages):
    if isinstance(messages, (str, bytes, bytearray)) or not isinstance(messages, Sequence) or not messages:
        raise ValueError("messages must be a non-empty sequence of chat messages")
    observations = []
    for message in messages:
        if not isinstance(message, Mapping):
            raise ValueError("each message must be a mapping")
        role = message.get("role")
        content = message.get("content")
        if type(role) is not str or not role or type(content) is not str:
            raise ValueError("each message must have non-empty string 'role' and string 'content'")
        if role != "user":
            continue
        try:
            payload = parse(content)
        except (ValueError, RecursionError):
            continue
        if type(payload) is not dict:
            continue
        receipt = payload.get("receipt")
        if type(receipt) is not dict or receipt.get("ok") is not True:
            continue
        event = receipt.get("event")
        if type(event) is not dict or event.get("action") != INSPECT["action"]:
            continue
        observation = event.get("observation")
        if type(observation) is not dict:
            raise ValueError("inspect receipt is missing an observation object")
        observations.append(_parse_routes(observation.get("routes")))
    return observations


def _choose_route(name, routes):
    if name == "always_a":
        return "A"
    if name == "service_only":
        return "A" if routes["A"]["service_s"] <= routes["B"]["service_s"] else "B"
    total_a = sum(routes["A"][field] for field in FIELDS)
    total_b = sum(routes["B"][field] for field in FIELDS)
    return "A" if total_a <= total_b else "B"


def scripted_teacher(name):
    """Return a public-history-only policy callable for the dispatch dialogue."""
    if type(name) is not str or name not in SCRIPTED_TEACHERS:
        raise ValueError(f"unknown scripted teacher: {name!r}")
    required_inspections = 2 if name == "repeat" else 1

    def decide(messages):
        observations = _public_observations(messages)
        if len(observations) < required_inspections:
            return {"action": {"type": "inspect"}}
        return {"submit": {"route": _choose_route(name, observations[-1])}}

    return decide


__all__ = [
    "SCRIPTED_TEACHERS",
    "plan_scenarios",
    "scripted_teacher",
    "validate_scenarios",
]
