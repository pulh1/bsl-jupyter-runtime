"""Package contracts of the new debugger and frame-selection implementation."""
import ast
from graphlib import TopologicalSorter
from pathlib import Path

from bsl_imports import imported_modules

ROOT = Path(__file__).parents[3] / "src" / "onec_runtime"


def test_debugger_cannot_depend_on_commands_frames_or_worker():
    packages = {
        "domain.execution": ("domain.execution",),
        "application.debugger": ("application.debugger",),
        "application.execution": ("application", "domain", "bsl"),
        "infrastructure.rdbg": (
            "application.debugger", "application.execution.access", "domain.execution.frames",
            "infrastructure.rdbg", "rdbg.models", "rdbg.xml_codec", "errors",
        ),
    }
    paths = {}
    for package in packages:
        for path in ROOT.joinpath(*package.split(".")).glob("*.py"):
            suffix = "" if path.stem == "__init__" else "." + path.stem
            paths[f"onec_runtime.{package}{suffix}"] = (package, path)

    graph = TopologicalSorter()
    for module, (package, path) in paths.items():
        tree = ast.parse(path.read_text(encoding="utf8"))
        for line, name in imported_modules(tree, package="onec_runtime." + package, modules=paths):
            if name in paths:
                graph.add(module, name)
            if not name.startswith("onec_runtime."):
                continue
            dep = name.removeprefix("onec_runtime.")
            assert any(dep == part or dep.startswith(part + ".") for part in packages[package]), (
                module, line, name,
            )
            if package == "infrastructure.rdbg" and path.stem != "maintenance":
                assert not dep.startswith(("application.execution", "domain.execution"))
    graph.prepare()
