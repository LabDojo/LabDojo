"""Small in-process Python interface to the same runtime used by the CLI.

Use LocalLab for a stateful command loop, or run_workflow for a complete
workflow. A local process is convenient for research and is not an isolation
boundary for untrusted software.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

__all__ = ["LocalLab", "run_workflow"]


def run_workflow(workflow: str | Path | None = None, *, layout: str | Path | None = None) -> dict[str, Any]:
    """Run a TOML workflow on a fresh workcell, defaulting to the bundled dye example."""
    from .simulator.run_workcell import DEFAULT_LAYOUT, DEFAULT_WORKFLOW, collect_run, load_workcell

    cell = load_workcell(DEFAULT_LAYOUT if layout is None else Path(layout),
                         DEFAULT_WORKFLOW if workflow is None else Path(workflow))
    cell.configure_executor("native")
    return collect_run(cell)


class LocalLab:
    """An independent session. Each command accepts CLI tokens and returns a public receipt.

    Use as a context manager. Command failures are reported in the receipt's
    ok and error fields. The caller does not need a socket or a key.
    """

    def __init__(self, scenario: str | Path | None = None):
        from .cli import session

        default = getattr(session, "SDK_SCENARIO", session.DEFAULT_SCENARIO)
        self._session = session.Session(default if scenario is None else Path(scenario))
        self._closed = False

    def __enter__(self) -> LocalLab:
        if self._closed:
            raise RuntimeError("This lab is closed")
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def command(self, *tokens: str) -> dict[str, Any]:
        """Pass separate CLI arguments, for example command("describe", "reader", "--available")."""
        from .cli.core import Core

        if self._closed:
            raise RuntimeError("This lab is closed")
        if not tokens or not all(isinstance(token, str) for token in tokens):
            raise TypeError("Provide a command and its arguments as separate strings")
        return Core.execute(self._session, list(tokens), interface="cli", caller="python").to_dict()

    def close(self) -> None:
        if not self._closed:
            self._session.close()
            self._closed = True
