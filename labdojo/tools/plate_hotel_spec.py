"""Runtime plate hotel constants from the StoreX STX_V0713 manual, pp. 12 and 28."""

MANUAL_URL = "https://www.liconic.com/download/files/STX_V0713.pdf"
STACKERS, LEVELS, PITCH = 2, 22, 23  # p. 28


def __getattr__(name):
    """Support older source-tree callers without loading generators at runtime."""
    if not name.startswith("_"):
        from importlib.util import find_spec

        if find_spec("labdojo.tools.plate_hotel_geometry") is not None:
            from . import plate_hotel_geometry
            return getattr(plate_hotel_geometry, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
