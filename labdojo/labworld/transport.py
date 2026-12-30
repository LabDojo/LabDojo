"""Session-level plate transport on the installed ring. Never set policy from agent input."""
from collections.abc import Mapping

from . import CONNECTED_LAYOUT_ID

MODES = ("auto", "explicit", "direct")
DEFAULT_MODE = "auto"
DEEP_ACTIONS = frozenset(("load_special", "unload_special"))
PICK_ACTIONS = frozenset(("pick_item", "return_item"))
INDEX_ACTIONS = frozenset(("load_item", "unload_item"))
LOCAL_ACTIONS = PICK_ACTIONS | INDEX_ACTIONS | DEEP_ACTIONS
VERSION = 4
NAMED_VERSION = 5
R1_VERSION = 6
DECK_VERSION = 7
CARRIER_VERSION = 8
DOCK_VERSION = 9
DECK_LAYOUT_VERSION = 10
CURRENT_VERSION = DECK_LAYOUT_VERSION
USAGE = "transfer PLATE --to DEVICE|PORT"
CARRIER_USAGE = "transfer CARRIER|RACK.SLOT --to DEVICE|PORT|home"


def usage(version):
    return CARRIER_USAGE if version is not None and version >= CARRIER_VERSION else USAGE


def carriers_enabled(layout_id, version):
    return layout_id == CONNECTED_LAYOUT_ID and type(version) is int and version >= CARRIER_VERSION


def deck_layout_enabled(layout_id, version):
    return layout_id == CONNECTED_LAYOUT_ID and type(version) is int and version >= DECK_LAYOUT_VERSION


def docking_enabled(layout_id, version):
    return layout_id == CONNECTED_LAYOUT_ID and type(version) is int and version >= DOCK_VERSION


def r1_enabled(layout_id, version):
    return layout_id == CONNECTED_LAYOUT_ID and version >= R1_VERSION


def default_scenario(path, mode=None):
    """Derive the current ring. Explicit archives retain the original version and bindings."""
    from labdojo.cli.scenario_inputs import expand_preview_scenario, load_raw_toml

    scenario, _ = load_raw_toml(path, label="scenario")
    expand_preview_scenario(scenario)
    mode = DEFAULT_MODE if mode is None else mode
    brief = "Use lab stations to find device entries and lab path --carrier ID --to DEVICE|PORT|home to preview a trip. "
    if mode == "explicit":
        brief += "Follow each planned hop with its own carrier, mover, action and destination."
    elif mode == "direct":
        brief += "Use transfer ID --to DEVICE|PORT|home. Direct shortens outer travel only. Local loaders still run."
    else:
        brief += "Use transfer ID --to DEVICE|PORT|home to follow the available route, or call movers individually."
    brief += (" Use list --kind carriers to find racks and items. Select an item by ID or occupied rack pocket. "
              "Use lab stations --carrier ID to find compatible destinations. The local arm uses the exchange "
              "port. Return the item to its home pocket before moving its rack.")
    brief += (" The line runs on lane.*. Use queue.* to wait off the lane, then dock.* for direct handoff. "
              "Parking at a dock does not load the device.")
    scenario["public"].update(version=CURRENT_VERSION, transport_mode=mode, brief=brief)
    return scenario


def policy(public, scenario, layout, fail):
    if any(isinstance(obj, Mapping) and "transport_mode" in obj
           for obj in (scenario, layout, scenario.get("hidden"))):
        fail("InvalidConfig", "transport_mode belongs under [public]")
    if layout.get("id") != CONNECTED_LAYOUT_ID or public["version"] < VERSION:
        if "transport_mode" in public:
            fail("InvalidConfig", "transport_mode requires full-v2 and scenario version 4 or later")
        return {}
    if public["version"] > CURRENT_VERSION:
        fail("InvalidConfig", "Unsupported ring scenario version")
    mode = public.get("transport_mode")
    if mode not in MODES:
        fail("InvalidConfig", "Set public.transport_mode to auto, explicit or direct")
    return {"transport_mode": mode}


def fields(source):
    """Archived manifests and receipts have no transport_mode key."""
    return {"transport_mode": source["transport_mode"]} if "transport_mode" in source else {}


def destination(inventory, target, *, version=3):
    """Resolve a station only when it has exactly one declared equipment entry.

    An empty dock or front buffer is never a substitute for an instrument seat.
    Never choose between several seats based on changing availability.
    """
    from .connected import installed, station_entries

    if target in inventory["ports"]:
        return target
    devices = inventory["devices"]
    if target not in devices and target.startswith("reader_"):
        reader = target.removeprefix("reader_")
        if devices.get(reader, {}).get("asset") == "absorbance_reader":
            target = reader
    if target not in devices:
        raise ValueError("Unknown destination. Check lab stations and list --kind ports")
    local = inventory.get("handling", {}).get(target) or inventory.get("dedicated", {}).get(target)
    if version >= CARRIER_VERSION and local:
        entries = local["entries"]
    else:
        entries = station_entries(installed(), target, version=version)
    if len(entries) == 1 and entries[0] in inventory["ports"]:
        return entries[0]
    if entries:
        limit = 6 if version >= R1_VERSION else 4
        options = ", ".join(entries[:limit]) + (", ..." if len(entries) > limit else "")
        raise ValueError(f"Multiple entries on {target}. Specify a port such as {options}")
    if version >= DOCK_VERSION:
        raise ValueError(f"No installed plate entry on {target}. Check lab stations for its dock")
    raise ValueError(f"No installed plate entry on {target}. Check lab stations for an explicit buffer")


def trip(snapshot, carrier, target):
    """One public planning surface for discovery, projection and live execution."""
    from .catalog import _inventory
    from .deck_layout import resolve_site
    target = resolve_site(snapshot, target)
    inventory = _inventory(snapshot)
    multi = carriers_enabled(snapshot.get("layout_id"), snapshot.get("task_version"))
    if multi:
        from .carrier_rules import resolve_source
        carrier = resolve_source(snapshot, carrier)
        if target == "home":
            item = inventory["carriers"][carrier]
            target = item.get("home") or item.get("staging")
            if not target:
                raise ValueError("No home assigned. Choose a destination port")
    to = (destination(inventory, target, version=snapshot.get("task_version", 3))
          if "transport_mode" in snapshot else target)
    return preview_to_port(snapshot, inventory, carrier, to)


def preview_to_port(snapshot, inventory, carrier, to):
    """Reuse one immutable inventory for a station search and for an exact trip."""
    from .route_plan import preview
    if snapshot.get("transport_mode") == "direct":
        from .direct import preview
    if inventory["carriers"].get(carrier, {}).get("kind") == "insert":
        from . import insert_plan
        plan = insert_plan.preview(inventory, carrier, to, snapshot["budget_remaining"], mode=snapshot["transport_mode"])
    else:
        plan = preview(inventory, carrier, to, snapshot["budget_remaining"])
    return {**plan, **fields(snapshot)}
