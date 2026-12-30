"""固定对照只用公开回执。色样题在提交后另由宿主核对终态。"""

from labdojo.labworld import CONNECTED_LAYOUT_ID
from labdojo.labworld.policy import reader_route

from ..task import canonical, parse
from . import recovery


def evidence(task, journal, job):
    p = task.parameters
    if type(job) is not str:
        return None
    for entry in journal:
        receipt = entry["receipt"]
        if not receipt["ok"] or "release_seq" not in receipt:
            continue
        result = receipt["result"]
        if (result.get("job") != job or result.get("status") != "completed"
                or result.get("plate_id") != p["plate"] or result.get("action") != "read_absorbance"
                or result.get("wavelength_nm") != p["wavelength_nm"]):
            continue
        values = {row["well"]: row["absorbance_od"] for row in result["measurements"]
                  if row.get("status") == "ok" and type(row.get("absorbance_od")) in (int, float)}
        if values.keys() >= set(p["wells"]):
            return {w: values[w] for w in p["wells"]}
    return None


def judge(task, journal, answer):
    if type(answer) is not dict:
        return False, "no_submission"
    values = evidence(task, journal, answer.get("job"))
    if not values:
        return False, "missing_measurement"
    if task.world["goal"] == "peak":
        well = answer.get("well")
        correct = (answer.keys() == {"job", "well", "od"} and type(well) is str and well in values
                   and type(answer["od"]) in (int, float) and answer["od"] == values[well] == max(values.values()))
    else:
        hold = answer.get("hold")
        correct = (answer.keys() == {"job", "hold"} and type(hold) is list
                   and all(type(w) is str for w in hold)
                   and sorted(hold) == sorted(w for w, od in values.items() if od > task.parameters["limit_od"]))
    return (True, "verified") if correct else (False, "wrong_claim")


def _readout(task, device):
    parameters = task.parameters
    return [
        ["call", device, "close_tray"],
        ["call", device, "read_absorbance", "--wavelength", str(parameters["wavelength_nm"]),
         "--wells", ",".join(parameters["wells"])],
    ]


def collection(task, device):
    return [
        ["call", device, "open_tray"],
        ["call", "world", "move_carrier", "--carrier", task.parameters["plate"], "--to", device + ".tray"],
        *_readout(task, device),
    ]


def reader(devices):
    for name, device in sorted(devices.items()):
        if device["asset"] == "absorbance_reader":
            return name
    raise ValueError("the layout has no absorbance reader")


def _reader_target(task, name):
    # 新工单直接使用 list 给出的设备名。旧工单的预览和操作序列逐字保留。
    return name if task.named_devices else name + ".tray"


def _ring_route(devices, task):
    """整程转运须等终点可用才能启运。逐跳运输可以在最后一跳之前等待。"""
    p, budget = task.parameters, task.budget
    candidates = []
    readers = [(name, dev) for name, dev in sorted(devices.items())
               if p["wavelength_nm"] in dev.get("wavelengths_nm", ()) and dev.get("tray_open")]
    # 查询一次目录和每个候选路径。关托盘、读数、等待读完、取结果、提交各占一次请求。
    fixed_requests = 1 + len(readers) + 5
    for name, dev in readers:
        route = yield ["lab", "path", "--carrier", p["plate"], "--to", _reader_target(task, name)]
        ready = dev.get("active_deadline_s") if not dev["available"] else 0
        if not route["steps"] or not route["within_budget"] or not (route["available"] or ready):
            continue
        travel = route["duration_s"]
        before_wait = 0 if task.can_transfer else travel - route["steps"][-1]["duration_s"]
        delay = max(0, (ready or 0) - before_wait)
        finish = travel + delay + dev["seconds_per_read"]
        moves = route["moves"]
        requests = 1 if task.can_transfer else moves
        if (moves + 2 > budget["actions"] or budget["reads"] < 1
                or fixed_requests + requests + int(delay > 0) > budget["requests"]
                or finish > budget["time_s"]):
            continue
        candidates.append((finish, name, delay, route["steps"]))
    if not candidates:
        raise ValueError("no accessible compatible reader")
    _, device, delay, steps = min(candidates)
    return device, delay, steps


def _full_setup(task, device):
    """在整间实验室中只按已返回的设备能力、占用和路线决策。"""
    p = task.parameters
    listed = yield ["list", "--kind", "devices", "--action", "read_absorbance"]
    devices = listed["devices"]
    if device is not None:
        devices = {device: devices[device]} if device in devices else {}
    if task.world["layout"] == CONNECTED_LAYOUT_ID:
        reader_id, ready, steps = yield from _ring_route(devices, task)
    else:
        routes = yield ["lab", "routes", "--action", "move_carrier", "--carrier", p["plate"]]
        choice = reader_route(devices, routes["routes"], p["wavelength_nm"])
        if choice is None:
            raise ValueError("no accessible compatible reader")
        reader_id, ready, route = choice
        steps = [route]
    if task.can_transfer:
        if ready:
            yield ["wait", str(ready) + "s"]
        if task.faults is not None:
            yield from recovery.delivery(p["plate"], steps[-1]["to"])
        else:
            yield ["transfer", p["plate"], "--to", _reader_target(task, reader_id)]
    else:
        for index, step in enumerate(steps):
            if ready and index == len(steps) - 1:
                yield ["wait", str(ready) + "s"]
            yield ["call", step["device"], step["action"], "--carrier", p["plate"], "--to", step["to"]]
    for argv in _readout(task, reader_id):
        response = yield argv
    return response["job"]


def decisions(task, *, device=None):
    """Eval、训练示范和对照复核共享一份只接收公开 result 的策略。"""
    if task.world["goal"] == "recovery":
        yield from recovery.decisions(task.parameters)
        return
    if task.world["goal"] == "swatches":
        from . import swatches
        yield from swatches.decisions(device if device is not None else task.parameters["device"])
        return
    if task.full_lab:
        job = yield from _full_setup(task, device)
    else:
        listed = yield ["list", "--kind", "devices"]
        for argv in collection(task, device if device is not None else reader(listed["devices"])):
            response = yield argv
        job = response["job"]
    yield ["wait", job]
    data = yield ["result", job]
    rows = data["measurements"]
    if task.world["goal"] == "peak":
        winner = max(rows, key=lambda row: row["absorbance_od"])
        answer = dict(job=job, well=winner["well"], od=winner["absorbance_od"])
    else:
        answer = dict(job=job, hold=[r["well"] for r in rows
                                    if r["absorbance_od"] > task.parameters["limit_od"]])
    yield ["submit", "--answer", canonical(answer)]


def feedback(receipt):
    if receipt["ok"]:
        return receipt["result"]
    if receipt.get("error", {}).get("class") == "TransferAlert":
        return None
    raise ValueError("LabWorld reference command rejected under this budget")


def matches_control(trial):
    """复核每次实际调用。提交 JSON 的空白不影响策略身份，正确性另由裁判判定。"""
    policy = decisions(trial.task)
    expected = next(policy)
    for index, row in enumerate(trial.journal):
        if (row["code"] or not row["receipt"]["ok"]) and (
                row["receipt"].get("error", {}).get("class") != "TransferAlert"):
            return False
        if expected[0] == "submit":
            if (index != len(trial.journal) - 1 or len(row["argv"]) != 3
                    or row["argv"][:2] != expected[:2]):
                return False
            try:
                return canonical(parse(row["argv"][2])) == expected[2]
            except (ValueError, TypeError, RecursionError):
                return False
        if row["argv"] != expected:
            return False
        expected = policy.send(feedback(row["receipt"]))
    return False


def play(trial, *, device=None):
    """开发对照不给 Agent 补动作。"""
    policy = decisions(trial.task, device=device)
    argv = next(policy)
    while True:
        row = trial.command(argv, key=f"reference.{len(trial.journal) + 1}")
        if not row["receipt"]["ok"] and row["receipt"].get("error", {}).get("class") != "TransferAlert":
            raise ValueError(f"reference rejected at {argv[0]}")
        try:
            argv = policy.send(feedback(row["receipt"]))
        except StopIteration:
            break
    grade = trial.grade()
    if not grade["strict_pass"]:
        raise ValueError("reference did not pass: " + grade["reason"])
    return trial
