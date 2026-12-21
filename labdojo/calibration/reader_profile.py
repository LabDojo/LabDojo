"""A versioned, data-only profile for fixed-duration absorbance reads.

A host opts in at workcell construction. This module works without a fitting
library. Loading a profile never changes the device catalog or a running lab.
"""

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re


PROFILE = "labdojo.reader-profile.v1"


def fields(obj, names, label):
    if type(obj) is not dict or obj.keys() != set(names):
        raise ValueError(f"unexpected or missing {label} fields")


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def _invalid_number(_):
    raise ValueError("non-finite JSON number")


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique,
                          parse_constant=_invalid_number)
    except RecursionError as exc:
        raise ValueError("JSON nesting is too deep") from exc


def checked_duration(value):
    # Software limits for the example, not manufacturer specifications.
    if type(value) not in (int, float) or not 1e-6 <= value <= 86_400:
        raise ValueError("expected seconds per read in [0.000001, 86400]")
    return float(value)


def identifier(value):
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", value):
        raise ValueError("invalid identifier")
    return value


@dataclass(frozen=True)
class Scope:
    layout_id: str
    device_id: str
    asset: str
    mode: str
    unit: str
    baseline_seconds_per_read: float

    def __post_init__(self):
        identifier(self.layout_id)
        identifier(self.device_id)
        if (self.asset, self.mode, self.unit) != ("absorbance_reader", "fixed", "s"):
            raise ValueError("expected fixed absorbance reader timing in seconds")
        checked_duration(self.baseline_seconds_per_read)

    @classmethod
    def parse(cls, data):
        fields(data, cls.__annotations__, "scope")
        return cls(**data)


@dataclass(frozen=True)
class ReaderProfile:
    scope: Scope
    source: str
    seconds_per_read: float

    def __post_init__(self):
        if type(self.scope) is not Scope or self.source not in ("synthetic", "local"):
            raise ValueError("invalid profile scope or source")
        checked_duration(self.seconds_per_read)

    def as_dict(self):
        return {"schema": PROFILE, **asdict(self)}

    @classmethod
    def parse(cls, data):
        fields(data, ("schema", "scope", "source", "seconds_per_read"), "profile")
        if data["schema"] != PROFILE:
            raise ValueError("unsupported reader profile schema")
        return cls(Scope.parse(data["scope"]), data["source"], data["seconds_per_read"])

    def build(self, catalog, layout, workflow):
        """A workcell_factory for load_workcell. Replace one matching instance only."""
        from labdojo.simulator.absorbance_reader import READ_OPTIONS
        from labdojo.simulator.run_workcell import Workcell

        scope = self.scope
        device = scope.device_id
        devices = layout["devices"]
        instance = devices.get(device)
        if (layout["id"] != scope.layout_id or not instance or instance["asset"] != scope.asset):
            raise ValueError("profile does not match the workcell and reader")
        parameters = instance.get("parameters", {})
        key = "seconds_per_read"
        baseline = parameters.get(key, catalog[scope.asset]["parameters"][key])
        if checked_duration(baseline) != scope.baseline_seconds_per_read:
            raise ValueError("profile baseline differs from the configured reader")
        optics = workflow.get("reader_optics", {})
        if type(optics) is not dict or type(optics.get(device, {})) is not dict:
            raise ValueError("expected reader optics by device")
        if optics.get(device, {}).get("timed", False):
            raise ValueError("a timed reader cannot use a fixed profile")
        # Per-read options switch the native reader to a different timing model.
        targeted = False
        for step in workflow["steps"]:
            action = step["action"]
            if action not in READ_OPTIONS:
                continue
            port = layout["ports"][step["port"]]
            if type(port) is not dict:
                raise ValueError("expected a workcell port")
            if port.get("device") != device:
                continue
            targeted = True
            if action != "read_absorbance" or any(k in step for k in READ_OPTIONS[action]):
                raise ValueError("profile only applies to fixed absorbance reads without options")
        if not targeted:
            raise ValueError("workflow has no read for the selected device")
        updated = {**instance, "parameters": {**parameters, key: self.seconds_per_read}}
        scoped = {**layout, "devices": {**devices, device: updated}}
        return Workcell(catalog, scoped, workflow)
