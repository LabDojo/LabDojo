"""Transfer challenges and a reference that uses only delivered CLI observations."""

from ..task import canonical

FIXTURE = "empty-delivery-v1"
STOPS = ("clariostar_2.tray", "bench.out")
INSTRUCTIONS = {
    "instruction.zh.md": "按 stops 的顺序把空板送到每个指定位置。只搬指定板，不得跳站。"
                         '最终交卷格式为 {"plate":"板号","port":"最后的完整位置名"}。\n',
    "instruction.md": "Deliver the empty plate to the exact ports in stops, in order. Move only that plate. "
                      'Submit {"plate":"plate ID","port":"final full port name"}.\n',
}
GUIDE = {
    "zh": "转运限用 transfer。若收到交接异常，下一次操作或交卷前须用 list --kind plates、"
          "list --kind carriers 或 lab path 核实该板当前位置。未确认前不得重发、操作设备、等待或取消作业。",
    "en": "Use transfer for transport. After a handoff alert, verify the plate's location with "
          "list --kind plates, list --kind carriers or lab path before any further action or submission. "
          "Do not retry, operate a device, wait or cancel a job before checking.",
}


def delivery(plate, destination):
    """Shared with the isolated control. Never inspect a task file, seed or rule."""
    while True:
        response = yield ["transfer", plate, "--to", destination]
        if response is not None:
            if response["to"] != destination:
                raise ValueError("unexpected transfer endpoint")
            return
        listed = yield ["list", "--kind", "plates"]
        current = next((p for p in listed["plates"] if p["id"] == plate and p["confirmed"]), None)
        if not current:
            raise ValueError("unconfirmed plate")
        if current["port"] == destination:
            return


def decisions(parameters, *, fixed=False):
    plate = parameters["plate"]
    for destination in parameters["stops"]:
        if fixed:
            # Query after each move, but deliberately ignore the answer and never adapt.
            yield ["transfer", plate, "--to", destination]
            yield ["list", "--kind", "plates"]
        else:
            yield from delivery(plate, destination)
    yield ["submit", "--answer", canonical({"plate": plate, "port": parameters["stops"][-1]})]


def judge(parameters, arrivals, position, answer):
    if type(answer) is not dict:
        return False, "no_submission"
    if not arrivals:
        return False, "missing_transfer"
    if arrivals != parameters["stops"]:
        return False, "incorrect_itinerary"
    if position != arrivals[-1]:
        return False, "unconfirmed_destination"
    if answer != {"plate": parameters["plate"], "port": position}:
        return False, "wrong_claim"
    return True, "verified"
