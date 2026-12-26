"""Check all import edges, including function-local, TYPE_CHECKING and literal imports."""
import ast
from graphlib import TopologicalSorter
from pathlib import Path

from bsl_imports import imported_modules

ROOT = Path(__file__).parents[2] / "src" / "onec_runtime"
CELL = "onec_runtime.bsl.compilation.cell.compiled_cell"
STATIC = ("bsl.source", "bsl.compilation.assembly", "bsl.compilation.cell.compiled_cell",
          "bsl.compilation.module.compiled_module")
ALLOWED = {
    "domain": ("domain.worker", *STATIC),
    "application": ("domain.worker", "application.worker", "worker_models", *STATIC, "bsl.compilation.module",
                    "bsl.language.lexer", "bsl.language.parser_target"),
    "infrastructure": ("domain.worker", "application.worker", "infrastructure.worker", *STATIC,
                       "application.debugger.models", "application.debugger.ports",
                       "bsl.module_catalog", "configuration_source", "errors", "epf_container",
                       "worker_stage_protocol", "worker_epf_template"),
}


def test_worker_imports():
    modules = {}
    for layer in ALLOWED:
        for path in (ROOT / layer / "worker").rglob("*.py"):
            suffix = path.relative_to(ROOT.parent).with_suffix("")
            if path.name == "__init__.py":
                suffix = suffix.parent
            modules[".".join(suffix.parts)] = path
    assert "onec_runtime.domain.worker.composition" in modules
    graph = TopologicalSorter()
    for name, path in modules.items():
        layer = name.split(".")[1]
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for line, imported in imported_modules(tree, package=package, modules=modules):
            if imported in modules:
                graph.add(name, imported)
            if imported == CELL:
                node, = (n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                         and n.lineno == line)
                assert {a.name for a in node.names} == {"MethodDecl"}, (path, line)
            if imported.startswith("onec_runtime"):
                dep = imported.removeprefix("onec_runtime.")
                assert any(dep == k or dep.startswith(k + ".") for k in ALLOWED[layer]), (
                    path, line, imported
                )
            elif layer != "infrastructure":
                assert imported.partition(".")[0] not in {
                    "os", "socket", "pathlib", "subprocess", "requests", "tests", "pytest",
                }, (path, line)
    graph.prepare()
