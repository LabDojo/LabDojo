"""Catalogues of the automated workstations kept outside instrument_assets.toml.

Each workstation batch (docs/design/workstation_expansion_plan.md) keeps its catalogue entries in its own
``<name>_assets.toml`` next to instrument_assets.toml, in the same schema, so the shared catalogue, the frozen V5
runtime bundle that packages it and the outputs that list it stay byte-identical. A batch file names the module
that implements its stations in a top-level ``module`` key; that module provides ``ASSETS`` (the station ids),
``manual(asset)`` and ``manual_text(asset)``.

The panel (/api/instruments, /api/manual/<id>) and the catalogue checks read every batch file through this module,
in file-name order after instrument_assets.toml, so adding a batch needs no change to the loaders.
"""

from copy import deepcopy
from importlib import import_module
from threading import Lock
import tomllib

from labdojo.paths import ROOT

BASE = ROOT / "instrument_assets.toml"

_CACHE_LOCK = Lock()
_TOML_CACHE = {}
_ALL_INSTRUMENTS_CACHE = None
_STATION_MODULES_CACHE = None
_MANUAL_ASSETS_CACHE = None


def _load(path):
    st = path.stat()
    sig = (st.st_mtime_ns, st.st_size)
    with _CACHE_LOCK:
        cached = _TOML_CACHE.get(path)
    if cached is not None and cached[0] == sig:
        return cached[1]
    with path.open("rb") as source:
        data = tomllib.load(source)
    with _CACHE_LOCK:
        _TOML_CACHE[path] = (sig, data)
    return data


def station_files():
    """The batch catalogue files, in file-name order."""
    return sorted(path for path in ROOT.glob("*_assets.toml") if path.name != BASE.name)


def catalog_signature():
    """Return a tuple signature of all *_assets.toml paths, mtime_ns and sizes under ROOT."""
    files = [BASE, *station_files()]
    sig = []
    for path in files:
        st = path.stat()
        sig.append((str(path), st.st_mtime_ns, st.st_size))
    return tuple(sig)


def station_catalog():
    """Catalogue entries of every batch file, merged in file-name order (a duplicate id is an error)."""
    merged = {}
    for path in station_files():
        for key, asset in _load(path)["instruments"].items():
            if key in merged:
                raise ValueError(f"Station {key} is listed in more than one catalogue file")
            merged[key] = asset
    return merged


def all_instruments():
    """instrument_assets.toml followed by every batch catalogue (the panel's /api/instruments order)."""
    global _ALL_INSTRUMENTS_CACHE
    sig = catalog_signature()
    with _CACHE_LOCK:
        cached = _ALL_INSTRUMENTS_CACHE
    if cached is not None and cached[0] == sig:
        return deepcopy(cached[1])
    base = _load(BASE)["instruments"]
    extra = station_catalog()
    overlap = sorted(set(base) & set(extra))
    if overlap:
        raise ValueError(f"Stations also listed in instrument_assets.toml: {', '.join(overlap)}")
    merged = base | extra
    with _CACHE_LOCK:
        _ALL_INSTRUMENTS_CACHE = (sig, merged)
    return deepcopy(merged)


def station_modules():
    """The modules named by the batch files (each provides ASSETS, manual and manual_text)."""
    global _STATION_MODULES_CACHE
    sig = catalog_signature()
    with _CACHE_LOCK:
        cached = _STATION_MODULES_CACHE
    if cached is not None and cached[0] == sig:
        return list(cached[1])
    modules = []
    for path in station_files():
        name = _load(path).get("module")
        if name:
            package, separator, suffix = name.partition(".")
            if separator and package in {"virtual_lab", "phase1_virtual_lab"}:
                name = f"labdojo.{suffix}"
            modules.append(import_module(name))
    with _CACHE_LOCK:
        _STATION_MODULES_CACHE = (sig, tuple(modules))
    return modules


def manual_module(asset):
    """The station module that documents ``asset``, or None."""
    for module in station_modules():
        if asset in getattr(module, "ASSETS", ()):
            return module
    return None


def manual_assets():
    """Every station id with an agent-visible manual."""
    global _MANUAL_ASSETS_CACHE
    sig = catalog_signature()
    with _CACHE_LOCK:
        cached = _MANUAL_ASSETS_CACHE
    if cached is not None and cached[0] == sig:
        return set(cached[1])
    assets = frozenset(asset for module in station_modules() for asset in getattr(module, "ASSETS", ()))
    with _CACHE_LOCK:
        _MANUAL_ASSETS_CACHE = (sig, assets)
    return set(assets)
