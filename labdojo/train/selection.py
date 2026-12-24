"""Select normalized two-step demonstrations for the synthetic dispatch task.

This selector applies only to the synthetic empty-carrier dispatch tutorial
task (one inspect action followed by one optimal route submission). It does not
assume a general shortest-solution step count for other LabDojo tasks.
"""

import json
import re

__all__ = ["select_demonstrations"]

_CANDIDATE_KEYS = frozenset({"scenario", "passed", "messages"})
_MESSAGE_KEYS = frozenset({"role", "content"})
_FEEDBACK_KEYS = frozenset({"receipt", "remaining"})
_RECEIPT_KEYS = frozenset({"id", "ok", "status", "event"})
_EVENT_KEYS = frozenset({"action", "observation", "cost"})
_RESOURCE_KEYS = frozenset({"actions", "reads", "time_s"})
_ROUTES = ("A", "B")
_ROUTE_KEYS = frozenset(_ROUTES)
_DURATION_KEYS = frozenset({"wait_s", "service_s", "delay_s"})
_REQUEST_ID_RE = re.compile(r"[a-zA-Z0-9_.-]{1,128}")


def _canonical(value):
    text = json.dumps(value, allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    text.encode("utf-8")
    return text


def _reject_constant(token):
    raise ValueError(f"non-finite JSON constant: {token}")


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _parse_json(text):
    if type(text) is not str:
        raise ValueError("JSON payload must be a string")
    try:
        text.encode("utf-8")
        value = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        _canonical(value)
    except (ValueError, RecursionError, UnicodeEncodeError) as exc:
        raise ValueError("invalid JSON payload") from exc
    return value


def _check_utf8_str(value, label, *, nonempty=False):
    if type(value) is not str:
        raise ValueError(f"{label} must be a string")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{label} must be valid UTF-8") from exc
    if nonempty and not value.strip():
        raise ValueError(f"{label} must be nonempty")
    return value


def _is_nonneg_int(value):
    return type(value) is int and value >= 0


def _validate_messages(messages):
    if type(messages) is not list or not messages:
        raise ValueError("messages must be a nonempty list")
    validated = []
    for index, entry in enumerate(messages):
        if type(entry) is not dict or entry.keys() != _MESSAGE_KEYS:
            raise ValueError("each message must be a dict with exactly role and content")
        expected_role = "user" if index % 2 == 0 else "assistant"
        role = entry["role"]
        if type(role) is not str or role != expected_role:
            raise ValueError("messages must alternate user and assistant starting with user")
        content = _check_utf8_str(entry["content"], "message content", nonempty=(expected_role == "user"))
        validated.append((role, content))
    return validated


def _parse_inspect(text):
    value = _parse_json(text)
    if type(value) is not dict or set(value) != {"action"}:
        raise ValueError("first assistant turn must be an action decision")
    action = value["action"]
    if type(action) is not dict or set(action) != {"type"} or action["type"] != "inspect":
        raise ValueError("first assistant action must be inspect")
    return value


def _parse_submit(text):
    value = _parse_json(text)
    if type(value) is not dict or set(value) != {"submit"}:
        raise ValueError("second assistant turn must be a submit decision")
    submit = value["submit"]
    if type(submit) is not dict or set(submit) != {"route"}:
        raise ValueError("submit decision must contain only route")
    route = submit["route"]
    if type(route) is not str or route not in _ROUTE_KEYS:
        raise ValueError("submitted route must be A or B")
    return value, route


def _parse_feedback(text):
    payload = _parse_json(text)
    if type(payload) is not dict or payload.keys() != _FEEDBACK_KEYS:
        raise ValueError("feedback must contain exactly receipt and remaining")

    receipt = payload["receipt"]
    if type(receipt) is not dict or receipt.keys() != _RECEIPT_KEYS:
        raise ValueError("receipt must contain exactly id, ok, status and event")
    req_id = receipt["id"]
    if type(req_id) is not str or not _REQUEST_ID_RE.fullmatch(req_id):
        raise ValueError("invalid receipt id")
    if receipt["ok"] is not True:
        raise ValueError("inspect receipt must have ok=true")
    if receipt["status"] != "open":
        raise ValueError("inspect receipt must leave episode open")

    event = receipt["event"]
    if type(event) is not dict or event.keys() != _EVENT_KEYS:
        raise ValueError("receipt event must contain exactly action, observation and cost")

    action = event["action"]
    if type(action) is not dict or set(action) != {"type"} or action["type"] != "inspect":
        raise ValueError("receipt event action must be inspect")

    cost = event["cost"]
    if type(cost) is not dict or cost.keys() != _RESOURCE_KEYS:
        raise ValueError("receipt cost must contain exactly actions, reads and time_s")
    if (
        type(cost["actions"]) is not int
        or cost["actions"] != 1
        or type(cost["reads"]) is not int
        or cost["reads"] != 1
        or type(cost["time_s"]) is not int
        or cost["time_s"] < 1
    ):
        raise ValueError("invalid inspect receipt cost")

    remaining = payload["remaining"]
    if type(remaining) is not dict or remaining.keys() != _RESOURCE_KEYS:
        raise ValueError("remaining budget must contain exactly actions, reads and time_s")
    if not all(_is_nonneg_int(remaining[key]) for key in _RESOURCE_KEYS):
        raise ValueError("remaining budget values must be nonnegative integers")

    observation = event["observation"]
    if type(observation) is not dict or set(observation) != {"routes"}:
        raise ValueError("inspect observation must contain only routes")
    routes = observation["routes"]
    if type(routes) is not dict or routes.keys() != _ROUTE_KEYS:
        raise ValueError("observed routes must contain exactly A and B")

    totals = {}
    for name in _ROUTES:
        durations = routes[name]
        if type(durations) is not dict or durations.keys() != _DURATION_KEYS:
            raise ValueError(f"route {name} must contain exactly wait_s, service_s and delay_s")
        if not all(_is_nonneg_int(durations[field]) for field in _DURATION_KEYS):
            raise ValueError(f"route {name} durations must be nonnegative integers")
        totals[name] = durations["wait_s"] + durations["service_s"] + durations["delay_s"]

    if totals["A"] == totals["B"]:
        raise ValueError("dispatch routes must not tie")
    best_route = "A" if totals["A"] < totals["B"] else "B"
    # Match dispatch_split: route labels alone do not create a new scenario.
    obs_key = tuple(sorted(_canonical(row) for row in routes.values()))
    feedback_key = _canonical(payload)
    return best_route, obs_key, feedback_key


def select_demonstrations(candidates):
    """Filter and normalize verified two-step dispatch demonstrations.

    Inputs must already have been independently re-verified by the host
    scheduler. Each candidate must be a dict with exact keys ``scenario``,
    ``passed``, and ``messages``.
    """
    if isinstance(candidates, (str, bytes, bytearray, dict)):
        raise ValueError("candidates must be an iterable of candidate dicts")
    try:
        iterator = iter(candidates)
    except TypeError as exc:
        raise ValueError("candidates must be an iterable of candidate dicts") from exc

    rows = []
    verified = 0
    failed = 0
    redundant = 0
    duplicate = 0
    selected = 0

    scenario_signatures = {}
    observation_scenarios = {}

    for item in iterator:
        if type(item) is not dict or item.keys() != _CANDIDATE_KEYS:
            raise ValueError("each candidate must be a dict with exactly scenario, passed and messages")
        scenario = _check_utf8_str(item["scenario"], "scenario", nonempty=True)
        passed = item["passed"]
        if type(passed) is not bool:
            raise ValueError("passed must be a boolean")
        validated = _validate_messages(item["messages"])
        verified += 1

        if not passed:
            failed += 1
            continue

        if len(validated) % 2 != 0 or len(validated) < 4:
            raise ValueError("passing dispatch trajectory must have at least two complete turns")
        if len(validated) > 4:
            redundant += 1
            continue

        (_, prompt_text), (_, inspect_text), (_, feedback_text), (_, submit_text) = validated
        inspect_decision = _parse_inspect(inspect_text)
        best_route, obs_key, feedback_key = _parse_feedback(feedback_text)
        submit_decision, submitted_route = _parse_submit(submit_text)
        if submitted_route != best_route:
            raise ValueError("submitted route does not match minimum total duration route")

        norm_inspect = _canonical(inspect_decision)
        norm_submit = _canonical(submit_decision)
        signature = (prompt_text, norm_inspect, feedback_key, norm_submit)

        previous_signature = scenario_signatures.get(scenario)
        if previous_signature is not None:
            if signature != previous_signature:
                raise ValueError(f"conflicting demonstrations for scenario {scenario!r}")
            duplicate += 1
            continue

        previous_scenario = observation_scenarios.get(obs_key)
        if previous_scenario is not None and previous_scenario != scenario:
            raise ValueError(
                f"different scenarios {previous_scenario!r} and {scenario!r} reuse the same observation"
            )

        scenario_signatures[scenario] = signature
        observation_scenarios[obs_key] = scenario
        rows.append(
            {
                "messages": [
                    {"role": "user", "content": prompt_text},
                    {"role": "assistant", "content": norm_inspect},
                    {"role": "user", "content": feedback_text},
                    {"role": "assistant", "content": norm_submit},
                ]
            }
        )
        selected += 1

    counts = {
        "verified": verified,
        "failed": failed,
        "redundant": redundant,
        "duplicate": duplicate,
        "selected": selected,
    }
    return rows, counts
