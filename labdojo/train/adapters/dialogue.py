"""Prompt and reply contract for the synthetic dispatch training loop."""

from labdojo.evalkit.engine import runtime_id
from labdojo.evalkit.task import canonical, parse

from ..env import EpisodeSpec, TrainEnv


def dispatch_spec(seed):
    if type(seed) is not int or not 0 <= seed < 1000:
        raise ValueError("dispatch training data requires a dev seed")
    return EpisodeSpec("dispatch", seed, max_turns=4)


def prompt(view):
    """Only public instructions, parameters and initial limits reach the tokenizer."""
    contract = (
        'Reply with exactly one JSON object per turn. No prose or markdown. '
        'Wrap the operation in {"action":{"type":"inspect"}}. '
        'After the observation, use {"submit":{"route":"A"}} or {"submit":{"route":"B"}}. '
        'You have at most four turns.'
    )
    initial = canonical({"parameters": view["parameters"], "limits": view["budget"]["limits"]})
    return [{"role": "user", "content": f'{view["instructions"]}\n{initial}\n{contract}'}]


def row(seed, index, partition):
    """Return one scenario, without answer keys. Only verl repeats it for GRPO."""
    env = TrainEnv()
    try:
        view = env.reset(dispatch_spec(seed))
        return {"data_source": "labdojo/dispatch", "agent_name": "labdojo", "prompt": prompt(view),
                "extra_info": {"index": index, "seed": seed, "partition": partition,
                               "task_sha256": view["task_sha256"], "runtime": runtime_id()}}
    finally:
        env.close()


def begin(env, raw_prompt, extra):
    if not isinstance(extra, dict) or extra.get("partition") not in ("train", "validation"):
        raise ValueError("invalid dispatch data partition")
    spec = dispatch_spec(extra.get("seed"))
    view = env.reset(spec)
    messages = prompt(view)
    if extra.get("runtime") != runtime_id() or extra.get("task_sha256") != view["task_sha256"]:
        raise ValueError("training task or runtime mismatch")
    if canonical(list(raw_prompt)) != canonical(messages):
        raise ValueError("prompt differs from the installed task")
    return spec, messages


def decision(text):
    """Bad model syntax spends a turn. It never invokes a parser for executable code."""
    try:
        value = parse(text)
    except (ValueError, RecursionError):
        return None
    if type(value) is not dict or set(value) not in ({"action"}, {"submit"}):
        return None
    return value


def feedback(step):
    remaining = {k: v for k, v in step.view["budget"]["remaining"].items() if k != "wall_s"}
    return {"role": "user", "content": canonical({"receipt": step.receipt, "remaining": remaining})}
