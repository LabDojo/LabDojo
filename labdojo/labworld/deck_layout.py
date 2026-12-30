"""Installed virtual plate sites. Carrier custody stays at stable LabWorld ports.

Version 10 changes the binding of *empty* ports to approved model sites. This
is an assignment on an installed platform, never a robot motion or hardware swap.
Only public site IDs cross the CLI. Mesh names and coordinates live in the panel.
"""

from dataclasses import dataclass

from labdojo.simulator.device_commands import ValidationError
from .transport import deck_layout_enabled


ACTION = "configure_deck"


@dataclass(frozen=True)
class Deck:
    defaults: dict[str, str]
    movable_sites: tuple[str, ...] = ()
    extensions: tuple[str, ...] = ()

    def choices(self, slot):
        site = self.defaults[slot]
        return self.movable_sites if site in self.movable_sites else (site,)

    def public(self):
        return {
            "configurable": bool(self.movable_sites),
            "defaults": dict(self.defaults),
            "choices": {key: list(self.choices(key)) for key in self.defaults},
            "extensions": list(self.extensions),
        }


def _four(*sites):
    return {f"deck_{i}": site for i, site in enumerate(sites, 1)}


# Labels identify sites on these models, not universal vendor coordinates.
# The three Flex heads share a geometry, never a mutable assignment.
_FLEX = Deck({"source": "D2", "destination": "D3"},
             tuple(f"{row}{column}" for row in "ABCD" for column in range(1, 4)))
DECKS = {
    **{k: _FLEX for k in ("liquid_handler", "liquid_handler_8ch", "liquid_handler_96")},
    "hamilton_microlab_star": Deck(_four("L2", "L3", "L4", "R4"), ("L1", "L2", "L3", "L4", "R4")),
    "beckman_biomek_i5_i7": Deck(_four("L", "C", "R", "30"), ("L", "C", "R", "20", "30")),
    "tecan_fluent_evo": Deck(_four("A", "B", "F1", "F3"), ("F1", "F2", "F3"), ("F1", "F2", "F3")),
    "integra_viaflo_96": Deck({"stage_a": "A", "stage_b": "B"}),
    "spt_dragonfly_discovery": Deck({"source_deck": "FEED", "target_deck_1": "STAGE", "target_deck_2": "RIGHT"},
                                   extensions=("FEED", "RIGHT")),
    "spt_mosquito_hv": Deck(_four("S1", "S2", "S3", "S4")),
}


def schema(asset):
    spec = DECKS[asset]
    return {
        "description": "Assign empty logical plate ports to installed sites. Read the device deck for current sites.",
        "arguments": {
            "placements": {"type": "object", "description": "Partial slot-to-site map. Submit swaps in one call."},
            "preset": {"type": "string", "enum": ["default"]},
        },
        "choices": spec.public()["choices"],
        "preconditions": "Idle device. Only confirmed empty slots may change. Supply placements or preset default.",
        "synchronous": True, "budget": ["actions"],
    }


def resolve_site(snapshot, target):
    """Resolve a physical destination at execution time, after request deduplication."""
    if not isinstance(target, str) or "." not in target:
        return target
    if not deck_layout_enabled(snapshot.get("layout_id"), snapshot.get("task_version")):
        return target
    owner, _, site = target.partition(".")
    if target not in snapshot.get("slots", {}):
        placements = snapshot.get("devices", {}).get(owner, {}).get("transport", {}).get("placements", {})
        for slot, location in placements.items():
            if location == site:
                return f"{owner}.{slot}"
    return target


def validate(device, asset, values):
    """Check syntax and installed options before a batch reserves any budget."""
    spec = DECKS[asset]
    hint = f"use read {device} deck"
    if ("placements" in values) == ("preset" in values):
        raise ValidationError("placements", "Specify --placements or --preset default", hint)
    if "preset" in values:
        return
    changes = values["placements"]
    if not changes or changes.keys() - spec.defaults.keys():
        raise ValidationError("placements", "Provide a nonempty map of installed slots", hint)
    for key, site in changes.items():
        if not isinstance(site, str) or site not in spec.choices(key):
            raise ValidationError("placements", f"Unsupported site for {key}", hint)
    if len(set(changes.values())) != len(changes):
        raise ValidationError("placements", "Each physical site can serve only one slot", hint)


def configure(ledger, snapshot, device, values, *, project):
    """Resolve the validated assignment against this step, never the batch's initial map."""
    from labdojo.cli.unified_family_registry import make_exec_err
    from labdojo.cli.unified_metered import deck_view

    dev = snapshot["devices"][device]
    spec = DECKS[dev["asset"]]
    hint = f"use read {device} deck"
    current = dev["transport"]["placements"]
    if not spec.movable_sites or ACTION not in dev["call_actions"]:
        raise make_exec_err("CommandRejected", "Fixed plate platform", hint)
    updated = {**current, **values.get("placements", spec.defaults)}
    if len(set(updated.values())) != len(updated):
        raise make_exec_err("CommandRejected", "Site assigned to another slot", "submit both assignments together")
    if dev["state"] != "idle" or dev["active_job"] is not None:
        error = "DeviceFaulted" if dev["state"] == "faulted" else "DeviceBusy"
        raise make_exec_err(error, f"{device} is unavailable", "wait or recover before retrying")
    changed = {k: [current[k], v] for k, v in updated.items() if current[k] != v}
    slots = deck_view(snapshot, device)["slots"]
    for key in changed:
        slot = slots[key]
        if not slot["confirmed"] or slot["block_reason"] and not slot["carrier"]:
            raise make_exec_err("CommandRejected", f"Unconfirmed or blocked port {device}.{key}", hint)
        if slot["carrier"] is not None:
            raise make_exec_err("PositionOccupied", f"{device}.{key} is occupied", "unload the plate before reassignment")
    ledger.charge({"actions": 1})
    if project:
        dev["transport"]["placements"] = updated
    else:
        ledger.unified_session.deck_placements[device] = updated
    return {"device": device, "action": ACTION, "status": "projected" if project else "configured",
            "placements": dict(updated), "changed": changed}
