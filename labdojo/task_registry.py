"""Instrument command extensions registered by the local host."""

WAVELENGTH = 450
FLUORESCENCE_NM = (485, 520)
_PLUGINS = {}


def task_plugins():
    """The preview has no bundled task plugins."""
    return _PLUGINS


def is_goal_task(task):
    return task in _PLUGINS


def task_version(spec):
    return spec.get("task_version", 1)


def plugin_actions(plugin, spec):
    actions = getattr(plugin, "ACTIONS", {})
    if task_version(spec) >= 2:
        actions = actions | getattr(plugin, "V2_ACTIONS", {})
    return actions
