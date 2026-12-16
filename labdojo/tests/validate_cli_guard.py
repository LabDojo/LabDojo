"""Verify that CLI adapters use public simulator APIs only."""

import ast
from functools import cache
from importlib.util import resolve_name
from pathlib import Path
import subprocess
import sys

from labdojo.paths import ROOT

CLI_DIR = ROOT / "cli"
MUTANT = "labdojo/cli/mutant.py"
RECEIVERS = frozenset({"self", "cls"})
LAZY_STATION_MODULES = {
    f"labdojo.simulator.{name}" for name in (
        "physchem_devices", "synthesis_devices", "analytical_devices",
        "biophysics_devices", "cell_bead_devices", "protein_characterization",
    )
}
EAGER_IMPORT_MESSAGE = "import labdojo.cli.stations eagerly loaded simulator modules"


def _private(name):
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _is_receiver(expr):
    return isinstance(expr, ast.Name) and expr.id in RECEIVERS


def _private_str(expr):
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str) and _private(expr.value):
        return expr.value
    return None


@cache
def legacy_modules():
    """Use all shipped simulator modules, independently of the private evaluator."""
    return {
        package + ".simulator." + name.stem
        for name in (ROOT / "simulator").glob("*.py")
        for package in ("labdojo", "virtual_lab", "phase1_virtual_lab")
    }


class _CliGuard(ast.NodeVisitor):
    """Resolve import aliases and receiver chains without importing CLI or legacy modules."""

    def __init__(self, filename):
        self.filename = filename
        self.package = ".".join(Path(filename).parts[:-1])
        self.modules = legacy_modules()
        self.bindings = {}
        self.violations = []
        self.patched = set()

    def _report(self, node, category, name):
        self.violations.append(f"{self.filename}:{node.lineno}:{node.col_offset + 1}: {category}: {name}")

    def _resolve(self, expr):
        if isinstance(expr, ast.Name):
            return self.bindings.get(expr.id)
        if isinstance(expr, ast.Attribute):
            receiver = self._resolve(expr.value)
            return f"{receiver}.{expr.attr}" if isinstance(receiver, str) else None
        return None

    def _dotted(self, expr):
        if isinstance(expr, ast.Name):
            return expr.id
        if isinstance(expr, ast.Attribute):
            prefix = self._dotted(expr.value)
            return f"{prefix}.{expr.attr}" if prefix else None
        return None

    def _legacy(self, expr):
        value = self._resolve(expr)
        return isinstance(value, str) and any(
            value == module or value.startswith(module + ".") for module in self.modules
        )

    def _bind(self, target, value=None):
        if isinstance(target, ast.Name):
            self.bindings[target.id] = value
        elif isinstance(target, (ast.Tuple, ast.List)):
            for element in target.elts:
                self._bind(element)

    def visit_Import(self, node):
        for item in node.names:
            root = item.name.split(".")[0]
            self.bindings[item.asname or root] = item.name if item.asname else root

    def visit_ImportFrom(self, node):
        module = node.module or ""
        if node.level:
            try:
                module = resolve_name("." * node.level + module, self.package)
            except ImportError:
                return
        for item in node.names:
            if item.name == "*":
                continue
            if module in self.modules and _private(item.name):
                self._report(item, "private-import", f"{module}.{item.name}")
            self.bindings[item.asname or item.name] = f"{module}.{item.name}"

    def visit_Attribute(self, node):
        if node.attr == "__dict__" and not _is_receiver(node.value):
            self._report(node, "private-dict", self._dotted(node) or "__dict__")
        elif _private(node.attr) and node not in self.patched:
            receiver = self._resolve(node.value)
            if receiver in self.modules:
                self._report(node, "private-module-attr", f"{receiver}.{node.attr}")
            elif not _is_receiver(node.value):
                self._report(node, "private-attr", node.attr)
        self.generic_visit(node)

    def _mark_patch(self, target):
        if isinstance(target, ast.Attribute) and self._legacy(target.value):
            name = self._dotted(target)
            if name:
                self._report(target, "monkeypatch", name)
                self.patched.add(target)

    def visit_Assign(self, node):
        for target in node.targets:
            self._mark_patch(target)
        self.generic_visit(node)
        value = self._resolve(node.value)
        for target in node.targets:
            self._bind(target, value)

    def visit_AnnAssign(self, node):
        self._mark_patch(node.target)
        self.generic_visit(node)
        self._bind(node.target, self._resolve(node.value) if node.value is not None else None)

    def visit_AugAssign(self, node):
        self._mark_patch(node.target)
        self.generic_visit(node)
        self._bind(node.target)

    def visit_Call(self, node):
        if isinstance(node.func, ast.Name):
            func = node.func.id
            if func == "setattr" and node.args:
                if self._legacy(node.args[0]):
                    self._report(node, "monkeypatch", self._dotted(node.args[0]))
                elif len(node.args) >= 2 and not _is_receiver(node.args[0]):
                    name = _private_str(node.args[1])
                    if name is not None:
                        self._report(node, "private-attr", name)
            elif func == "getattr" and len(node.args) >= 2 and not _is_receiver(node.args[0]):
                name = _private_str(node.args[1])
                if name is not None:
                    self._report(node, "private-attr", name)
            elif func == "vars" and node.args and not _is_receiver(node.args[0]):
                self._report(node, "private-dict", self._dotted(node.args[0]) or "vars")
        self.generic_visit(node)

    def visit_ClassDef(self, node):
        # The station API explicitly exposes these two extension bases. All
        # other simulator classes, including new modules, remain guarded.
        extension_bases = {
            "labdojo.simulator.station_protocol.DeviceFault",
            "labdojo.simulator.dna_chain_workcell.DnaChainClock",
        }
        for base in node.bases:
            if self._legacy(base) and self._resolve(base) not in extension_bases:
                self._report(node, "subclass", self._dotted(base))
        for expr in [*node.bases, *node.keywords, *node.decorator_list]:
            self.visit(expr)
        outer = self.bindings
        self.bindings = dict(outer)
        self.bindings[node.name] = None
        for statement in node.body:
            self.visit(statement)
        self.bindings = outer

    def _arguments(self, node):
        args = node.args
        return [*args.posonlyargs, *args.args, *args.kwonlyargs,
                *(item for item in (args.vararg, args.kwarg) if item is not None)]

    def visit_FunctionDef(self, node):
        expressions = [*node.decorator_list, *node.args.defaults,
                       *(item for item in node.args.kw_defaults if item is not None)]
        expressions += [arg.annotation for arg in self._arguments(node) if arg.annotation is not None]
        if node.returns is not None:
            expressions.append(node.returns)
        for expr in expressions:
            self.visit(expr)
        outer = self.bindings
        scope = dict(outer)
        for arg in self._arguments(node):
            scope[arg.arg] = None
        scope[node.name] = None
        self.bindings = scope
        for statement in node.body:
            self.visit(statement)
        self.bindings = outer

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_For(self, node):
        self.visit(node.iter)
        self._bind(node.target)
        for statement in [*node.body, *node.orelse]:
            self.visit(statement)

    visit_AsyncFor = visit_For

    def visit_With(self, node):
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                self._bind(item.optional_vars)
        for statement in node.body:
            self.visit(statement)

    visit_AsyncWith = visit_With

    def visit_ExceptHandler(self, node):
        if node.type is not None:
            self.visit(node.type)
        if node.name:
            self.bindings[node.name] = None
        for statement in node.body:
            self.visit(statement)

    def visit_NamedExpr(self, node):
        self.visit(node.value)
        self._bind(node.target)


def scan_source(source, filename=MUTANT):
    guard = _CliGuard(filename)
    guard.visit(ast.parse(source, filename=filename))
    return guard.violations


def scan_cli():
    violations = []
    for path in sorted(CLI_DIR.rglob("*.py")):
        filename = path.relative_to(ROOT.parent).as_posix()
        violations.extend(scan_source(path.read_text(encoding="utf-8"), filename))
    return violations


def _violation(line, column, category, name):
    return f"{MUTANT}:{line}:{column}: {category}: {name}"


def _expect(label, source, expected):
    actual = scan_source(source)
    if actual == expected:
        print(f"ok   {label}")
        return True
    print(f"FAIL {label}: expected {expected}, got {actual}")
    return False


def check_legacy_manifest():
    modules = legacy_modules()
    required = {"labdojo.simulator.run_workcell", "labdojo.simulator.device_commands",
                "labdojo.simulator.station_catalog", "labdojo.simulator.liquid_model"}
    missing = sorted(required - modules)
    if missing:
        print(f"FAIL legacy manifest extraction: missing {missing}")
        return False
    if any("examples" in name for name in modules):
        print("FAIL legacy manifest extraction: .toml entries became modules")
        return False
    print(f"ok   legacy manifest extraction: {len(modules)} simulator modules")
    return True


def check_lazy_station_imports():
    child = subprocess.run(
        [sys.executable, "-B", "-c",
         "import sys; import labdojo.cli.stations; print(*sorted(sys.modules), sep='\\n')"],
        cwd=ROOT.parent, capture_output=True, text=True, check=True,
    )
    loaded = sorted(LAZY_STATION_MODULES.intersection(child.stdout.splitlines()))
    if loaded:
        print(f"FAIL {EAGER_IMPORT_MESSAGE}: {', '.join(loaded)}")
        return False
    print("ok   station import leaves batch simulator modules unloaded")
    return True


def check_mutations():
    ok = True
    ok &= _expect("unapproved station base",
                  "from labdojo.simulator.station_protocol import DeviceState\nclass State(DeviceState): pass\n",
                  [_violation(2, 1, "subclass", "DeviceState")])
    ok &= _expect("private-import mutation",
                  "from labdojo.simulator.run_workcell import _hidden\n",
                  [_violation(1, 44, "private-import", "labdojo.simulator.run_workcell._hidden")])
    for package in ("virtual_lab", "phase1_virtual_lab"):
        module = f"{package}.simulator.run_workcell"
        ok &= _expect(f"private-import through {package}",
                      f"from {module} import _hidden\n",
                      [_violation(1, len(f"from {module} import ") + 1, "private-import", f"{module}._hidden")])
    ok &= _expect("private-module-attr mutation",
                  "import labdojo.simulator.device_commands as dc\ndc._arguments\n",
                  [_violation(2, 1, "private-module-attr", "labdojo.simulator.device_commands._arguments")])
    ok &= _expect("private-attr mutation",
                  "cell._state\n",
                  [_violation(1, 1, "private-attr", "_state")])
    ok &= _expect("monkeypatch mutation",
                  "import labdojo.simulator.device_commands as dc\ndc.START_COMMANDS = {}\n",
                  [_violation(2, 1, "monkeypatch", "dc.START_COMMANDS")])
    ok &= _expect("subclass mutation",
                  "from labdojo.simulator.run_workcell import Workcell\nclass X(Workcell):\n    pass\n",
                  [_violation(2, 1, "subclass", "Workcell")])
    ok &= _expect("module alias mutation",
                  "import labdojo.simulator.run_workcell as rw\nrw._x\n",
                  [_violation(2, 1, "private-module-attr", "labdojo.simulator.run_workcell._x")])
    ok &= _expect("setattr monkeypatch mutation",
                  "import labdojo.simulator.device_commands as dc\nsetattr(dc, 'START_COMMANDS', {})\n",
                  [_violation(2, 1, "monkeypatch", "dc")])
    ok &= _expect("subclass via module alias mutation",
                  "import labdojo.simulator.run_workcell as rw\nclass X(rw.Workcell):\n    pass\n",
                  [_violation(2, 1, "subclass", "rw.Workcell")])
    ok &= _expect("getattr private-attr mutation",
                  "getattr(cell, '_state')\n",
                  [_violation(1, 1, "private-attr", "_state")])
    ok &= _expect("getattr default private-attr mutation",
                  "getattr(cell, '_state', None)\n",
                  [_violation(1, 1, "private-attr", "_state")])
    ok &= _expect("vars private-dict mutation",
                  "vars(cell)['_state']\n",
                  [_violation(1, 1, "private-dict", "cell")])
    ok &= _expect("dunder dict private-dict mutation",
                  "cell.__dict__['_state']\n",
                  [_violation(1, 1, "private-dict", "cell.__dict__")])
    ok &= _expect("setattr private-attr mutation",
                  "setattr(cell, '_state', 1)\n",
                  [_violation(1, 1, "private-attr", "_state")])
    return ok


def check_no_false_positives():
    samples = {
        "station error subclass": "from labdojo.simulator.station_protocol import DeviceFault\nclass E(DeviceFault): pass\n",
        "station clock subclass": "from labdojo.simulator.dna_chain_workcell import DnaChainClock\nclass Clock(DnaChainClock): pass\n",
        "self._x = 1": "class C:\n    def f(self):\n        self._x = 1\n",
        "cell.auto_transport = False": "def f(cell):\n    cell.auto_transport = False\n",
        "from labdojo.cli.units import parse_quantity":
            "from labdojo.cli.units import parse_quantity\n",
        "dunder attribute": "cell.__class__\n",
        "self.__dict__": "class C:\n    def f(self):\n        return self.__dict__\n",
        "vars(self)": "class C:\n    def f(self):\n        return vars(self)\n",
        "vars(cls)": "class C:\n    @classmethod\n    def f(cls):\n        return vars(cls)\n",
        "getattr public": "getattr(cell, 'time_s', 0)\n",
        "setattr public": "setattr(cell, 'auto_transport', False)\n",
    }
    ok = True
    for label, source in samples.items():
        ok &= _expect(f"no false positive: {label}", source, [])
    return ok


def main():
    ok = check_legacy_manifest()
    ok &= check_lazy_station_imports()
    violations = scan_cli()
    if violations:
        ok = False
        print(f"FAIL real CLI scan: {len(violations)} violation(s)")
        for item in violations:
            print("  " + item)
    else:
        print("ok   real CLI scan: no violations")
    ok &= check_mutations()
    ok &= check_no_false_positives()
    if not ok:
        print("cli guard checks failed")
        return 1
    print("cli guard checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
