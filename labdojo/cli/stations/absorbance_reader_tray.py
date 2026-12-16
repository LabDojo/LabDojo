"""读板仪托盘：显式场景下的 open_tray 和 close_tray。接口说明见 common.py。

这套登记带 explicit_only，只在场景 access = "explicit" 时生效。pilot_dev 不带这个开关，
读板仪完全走试点路径。actions 里只放托盘的两个动作，读数动作 read_absorbance 和
read_fluorescence 仍是试点实现。登记之后显式场景里搬板不再替读板仪关托盘：搬入前
托盘要由 agent 打开，搬入后托盘保持开着，close_tray 之后才能读数。

读板仪不在 Workcell.device_command 的范围内，这里直接调用读板仪对象的公开方法。
内核只在 idle 状态接受开关托盘（instrument_assets.toml 里读板仪的 commands 表），
所以读板仪故障时拒绝，要先 recover。开关托盘不要求板在托盘上。
"""

from dataclasses import replace

from .common import Station, access_actions


def _apply_open(session, device, values):
    with session.synchronous_clock():
        session.device_object(device).open_tray()


def _apply_close(session, device, values):
    with session.synchronous_clock():
        session.device_object(device).close_tray()


def _idle_only(action, tray_state):
    return replace(action, allow_faulted=False,
                   preconditions=f"no running job, the reader not faulted and the tray {tray_state}")


_ACTIONS = access_actions("tray", apply_open=_apply_open, apply_close=_apply_close)

STATION = Station("absorbance_reader", access="tray", explicit_only=True, actions={
    "open_tray": _idle_only(_ACTIONS["open_tray"], "closed"),
    "close_tray": _idle_only(_ACTIONS["close_tray"], "open"),
})
