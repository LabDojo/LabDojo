"""Local synthetic dispatch environment for TRL GRPO's environment factory."""

import json

from labdojo.evalkit.task import canonical, parse

from ..dispatch import INSPECT, ROUTES, dispatch_split
from ..env import TrainEnv
from ..rewards import verify_reward
from .dialogue import dispatch_spec


TOOL_ITERATIONS = dispatch_spec(0).max_turns
_PROMPT = (
    "Dispatch one empty carrier along the faster of routes A and B. "
    "Call inspect once to observe both routes. Total time is wait_s + service_s + delay_s. "
    "Call submit with route A or B after comparing the totals. "
    "When a tool reports done=true, finish your response without calling another tool."
)


def _prompt():
    return [{"role": "user", "content": _PROMPT}]


def _remaining(budget):
    return {name: budget[name] for name in ("actions", "reads", "time_s")}


def _initial(inspect_time_s, limits):
    return "\n\nInitial limits: " + canonical({"inspect_time_s": inspect_time_s, "remaining": _remaining(limits)})


def _result(receipt, remaining, done):
    result = {"ok": receipt["ok"], "done": done, "remaining": _remaining(remaining)}
    if "event" in receipt:
        result["observation"] = receipt["event"]["observation"]
    for key in ("error", "resource"):
        if key in receipt:
            result[key] = receipt[key]
    return canonical(result)


def dispatch_rows(train_size=32, validation_size=8, *, seed=17):
    """One host row per scenario, with the seed separate from the model prompt."""
    split = dispatch_split(train_size, validation_size, seed=seed)
    return {
        name: [{"prompt": _prompt(), "dispatch_seed": item} for item in seeds]
        for name, seeds in (("train", split.train), ("validation", split.validation))
    }


class LabDojoEnv:
    """A reusable TRL environment with one private Train episode per reset."""

    def __init__(self):
        self._env = None
        self._closed = False

    def reset(self, *, prompt, dispatch_seed) -> str:
        """Consume the host dataset columns and return public initial limits."""
        # Invalidate the previous episode even if the new row fails validation.
        if self._env is not None:
            self._env.close()
            self._env = None
        if prompt != _prompt():
            raise ValueError("prompt differs from the dispatch tool instructions")
        spec = dispatch_spec(dispatch_seed)
        env = TrainEnv()
        view = env.reset(spec)
        self._env, self._spec, self._closed = env, spec, False
        return _initial(view["parameters"]["inspect_time_s"], view["budget"]["remaining"])

    def _active(self):
        if self._env is None:
            raise ValueError("reset the dispatch environment before use")
        return self._env

    def _call(self, decision) -> str:
        env = self._active()
        if self._closed:
            return canonical({"ok": False, "done": True, "error": "episode_closed"})
        step = env.step(decision)
        self._closed = step.terminated or step.truncated
        return _result(step.receipt, step.view["budget"]["remaining"], self._closed)

    def inspect(self) -> str:
        """Observe the waiting, service and delay times for routes A and B."""
        return self._call(INSPECT)

    def submit(self, route: str) -> str:
        """Submit a route choice and end the episode once accepted.

        Args:
            route: The selected route. (choices: ["A", "B"])
        """
        decision = {"submit": {"route": route}} if type(route) is str and route in ROUTES else None
        return self._call(decision)

    def get_reward(self) -> float:
        """Seal the episode and replay it to obtain a training reward."""
        record = self._active().finish()
        self._closed = True
        return float(verify_reward(record, self._spec)["reward"])


def tool_examples(rows):
    """Render verified dispatch messages in the same tool protocol as the live TRL environment."""
    from transformers.utils import get_json_schema

    env = LabDojoEnv()
    tools = json.dumps([get_json_schema(env.inspect), get_json_schema(env.submit)])

    def call(name, arguments):
        # Keep arguments as JSON strings so Arrow cannot insert missing keys into {}.
        function = {"name": name, "arguments": json.dumps(arguments)}
        return {"role": "assistant", "content": "", "tool_calls": [{"type": "function", "function": function}]}

    examples = []
    for row in rows:
        initial, inspect, observed, submit = row["messages"]
        # The dispatch prompt has a single public limits line immediately before its JSON contract.
        if parse(inspect["content"]) != INSPECT:
            raise ValueError("expected a verified inspection")
        limits = parse(initial["content"].rsplit("\n", 2)[-2])
        start = _initial(limits["parameters"]["inspect_time_s"], limits["limits"])
        payload = parse(observed["content"])
        receipt = _result(payload["receipt"], payload["remaining"], False)
        examples.append({"tools": tools, "messages": [
            {"role": "user", "content": _PROMPT + start},
            call("inspect", {}),
            {"role": "tool", "name": "inspect", "content": receipt},
            call("submit", parse(submit["content"])["submit"]),
        ]})
    return examples
