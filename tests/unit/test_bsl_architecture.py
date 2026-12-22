"""Dependency boundaries of the static BSL packages, independent of runtime imports."""

import ast
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

import pytest
from bsl_imports import imported_modules

BSL = Path(__file__).parents[2] / "src" / "onec_runtime" / "bsl"
PREFIX = "onec_runtime.bsl."

# Permitted project dependencies, relative to onec_runtime.bsl.
ALLOWED = {
    "source": (),
    "source.coordinates": (),
    "source.mapping": ("source.coordinates",),
    "source.artifacts": ("source.coordinates",),
    "language": ("language", "source"),
    "compilation": (),
    "compilation.cell": ("compilation.cell", "language", "source"),
    "compilation.module": ("compilation.module", "language", "source"),
    "compilation.assembly": (
        "compilation.assembly",
        "compilation.cell.compiled_cell",
        "compilation.module.compiled_module",
        "source",
    ),
}
FORBIDDEN_ROOTS = {
    "onec_runtime",
    "onec_runtime_build",
    "onec_runtime_jupyter",
    "onec_runtime_mcp",
    "tests",
    "tools",
    "integration",
    "packages",
    "parsergen",
    "pytest",
    "IPython",
    "jupyter_client",
    "mcp",
    "vscode",
}


def _allowed(owner: str, target: str) -> bool:
    if not target.startswith(PREFIX):
        return target.partition(".")[0] not in FORBIDDEN_ROOTS
    layer = owner.removeprefix(PREFIX)
    while layer and layer not in ALLOWED:
        layer = layer.rpartition(".")[0]
    return any(
        target == PREFIX + dep or target.startswith(PREFIX + dep + ".")
        for dep in ALLOWED[layer]
    )


def _check_dependencies(root: Path) -> None:
    modules = {}
    for directory in ("source", "language", "compilation"):
        for path in sorted((root / directory).rglob("*.py")):
            relative = path.relative_to(root).with_suffix("")
            if path.name == "__init__.py":
                relative = relative.parent
            modules[PREFIX + ".".join(relative.parts)] = path

    graph: TopologicalSorter[str] = TopologicalSorter()
    violations = []
    for owner, path in modules.items():
        package = owner if path.name == "__init__.py" else owner.rpartition(".")[0]
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for line, target in imported_modules(tree, package=package, modules=modules):
            if not _allowed(owner, target):
                location = path.relative_to(root).as_posix()
                violations.append(f"{location}:{line} imports {target}")
            if target in modules:
                graph.add(owner, target)
    assert not violations, "\n".join(violations)
    try:
        graph.prepare()
    except CycleError as error:
        # Predecessors are imports, so display the cycle from importer to imported.
        raise AssertionError(
            "BSL import cycle: " + " -> ".join(reversed(error.args[1]))
        ) from None


def test_static_bsl_dependencies() -> None:
    for package in ("source", "language", "compilation/cell", "compilation/module", "compilation/assembly"):
        assert (BSL / package / "__init__.py").is_file()
    _check_dependencies(BSL)


@pytest.mark.parametrize(
    ("module", "statement"),
    [
        ("source/coordinates", "from .mapping import Copy"),
        ("source/mapping", "from . import artifacts as a"),
        ("source/artifacts", "from .mapping import MappedSource"),
        ("source/mapping", "from ..language.lexer import Token"),
        ("source/mapping", "from onec_runtime.bsl import LineIndex"),
        (
            "language/lexer",
            "if TYPE_CHECKING:\n    from ..compilation.cell import syntax",
        ),
        (
            "language/parser_target",
            'import_module("..compilation.cell.compiler", __package__)',
        ),
        (
            "language/parser_target",
            "from onec_runtime_build.parser_artifact_identity import ParserArtifactManifest",
        ),
        (
            "language/module_syntax",
            "from onec_runtime.capture_source import SourceVersionRef",
        ),
        (
            "language/__init__",
            "from onec_runtime_build import parser_target_development",
        ),
        ("compilation/cell/compiler", "from onec_runtime import execution"),
        (
            "compilation/cell/semantics",
            "import onec_runtime.bsl.diagnostics as diagnostics",
        ),
        ("compilation/cell/syntax", "def f():\n    import onec_runtime_jupyter"),
        (
            "compilation/cell/emission",
            'importlib.import_module("onec_runtime.bsl.module_catalog")',
        ),
        ("compilation/cell/compiled_cell", "from tests.unit import helpers"),
        ("compilation/module/syntax", "from onec_runtime.performance_profile import PhaseRecorder"),
        ("compilation/module/semantics", "from ...module_catalog import CommonModuleDescriptor"),
        ("compilation/module/emission", "from ..cell.emission import emit_method"),
        ("compilation/assembly/layout", "from ..module.syntax import parse_module"),
        ("compilation/assembly/layout", "from ..cell.compiler import BslCompiler"),
        ("compilation/assembly/layout", "from ...language.lexer import tokenize"),
        ("compilation/assembly/coordinates", "from onec_runtime.session import RuntimeSession"),
        ("compilation/assembly/layout", "import onec_runtime.worker_epf"),
    ],
)
def test_reject_forbidden_imports(tmp_path: Path, module: str, statement: str) -> None:
    path = tmp_path / f"{module}.py"
    path.parent.mkdir(parents=True)
    path.write_text(statement, encoding="utf-8")
    with pytest.raises(AssertionError, match=rf"{module}\.py:\d+ imports"):
        _check_dependencies(tmp_path)


def test_report_cycle_through_package_import(tmp_path: Path) -> None:
    package = tmp_path / "language"
    package.mkdir()
    (package / "lexer.py").write_text("from . import parser_target", encoding="utf-8")
    (package / "parser_target.py").write_text(
        "from .lexer import Token", encoding="utf-8"
    )
    with pytest.raises(AssertionError, match=r"cycle: .*lexer.*parser_target"):
        _check_dependencies(tmp_path)
