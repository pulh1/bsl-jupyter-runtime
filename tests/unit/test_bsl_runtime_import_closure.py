from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest
from bsl_imports import imported_modules

WORKSPACE = Path(__file__).parents[2]
sys.path.insert(0, str(WORKSPACE / "src"))

PRODUCT_ROOTS = (
    WORKSPACE / "src" / "onec_runtime",
    WORKSPACE / "packages" / "mcp" / "src" / "onec_runtime_mcp",
    WORKSPACE / "packages" / "jupyter" / "src" / "onec_runtime_jupyter",
)
FORBIDDEN_RUNTIME_IMPORTS = frozenset(
    {"parsergen", "onec_runtime_build", "win32com", "pythoncom", "comtypes"}
)


def test_runtime_has_no_separate_worker_parser_artifacts() -> None:
    """Runtime parsing has one full-AST artifact, not a Worker sidecar."""
    removed = (
        WORKSPACE / "grammar/bsl-worker-reload.semantic",
        WORKSPACE / "src/onec_runtime/bsl/generated_worker_semantic_parser.py",
        WORKSPACE / "src/onec_runtime/bsl/worker_projection.py",
    )

    assert all(not path.exists() for path in removed)


def test_product_runtime_sources_have_no_build_or_com_imports() -> None:
    """The parser build adapter, parsergen, and COM stay outside product imports."""
    violations: list[tuple[str, str]] = []
    for root in PRODUCT_ROOTS:
        for path in root.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for _, imported in imported_modules(tree):
                if imported.split(".", 1)[0].casefold() in FORBIDDEN_RUNTIME_IMPORTS:
                    violations.append((path.relative_to(WORKSPACE).as_posix(), imported))

    assert violations == []


def test_clean_compiler_and_worker_projection_do_not_load_parsergen_or_com() -> None:
    """The static compiler and shared Worker parser require no runtime session."""
    script = r'''
import json
from pathlib import Path
import sys

workspace = Path.cwd()
sys.path.insert(0, str(workspace / "src"))

from onec_runtime import bsl
from onec_runtime.bsl.compilation.cell.compiler import BslCompiler
from onec_runtime.bsl.full_ast_worker_projection import parse_full_ast_module
from onec_runtime.bsl.source.artifacts import SourceRef, SourceUnitKind, source_sha256
from onec_runtime.bsl.source.coordinates import SourceSpan
from onec_runtime.bsl.source.mapping import CopyHit

assert bsl.SourceSpan is SourceSpan
assert "MappingRelation" not in bsl.__all__
assert not hasattr(bsl, "MappingRelation")
source = "X=1; Функция F() Возврат X; КонецФункции"
ref = SourceRef(SourceUnitKind.NOTEBOOK_CELL, "import-fence", 1, source_sha256(source))
compiled = BslCompiler().compile(source, ref)
assert compiled.body is not None and compiled.declarations[0].source is compiled.visible
template = compiled.body.template
start = template.text.index("X")
name = SourceSpan(start, start + 1)
assert template.source_map.project(name).hits == (CopyHit(name, SourceSpan(0, 1)),)
model = parse_full_ast_module("Процедура P() X=1; КонецПроцедуры")
assert model.methods[0].name == "P"
assert "onec_runtime.bsl.source_maps" not in sys.modules
assert "onec_runtime.bsl.semantic_lowering" not in sys.modules
assert "onec_runtime.execution" not in sys.modules
forbidden = {"parsergen", "win32com", "pythoncom", "comtypes"}
loaded = sorted(
    name
    for name in sys.modules
    if name.split(".", 1)[0].casefold() in forbidden
)
build_adapters = sorted(
    name for name in sys.modules if name.split(".", 1)[0] == "onec_runtime_build"
)
lsp_source_publication = sorted(
    name for name in sys.modules if name == "onec_runtime.source_state"
)
print(json.dumps({
    "forbidden": loaded,
    "build_adapters": build_adapters,
    "lsp_source_publication": lsp_source_publication,
}))
'''
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=WORKSPACE,
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {
        "forbidden": [],
        "build_adapters": [],
        "lsp_source_publication": [],
    }


@pytest.mark.parametrize("package", ["module", "assembly"])
def test_worker_static_imports_stay_independent(package: str) -> None:
    script = r"""
import importlib
from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd() / "src"))
package = importlib.import_module("onec_runtime.bsl.compilation." + sys.argv[1])
for path in Path(package.__file__).parent.glob("*.py"):
    if path.stem != "__init__":
        importlib.import_module(package.__name__ + "." + path.stem)
forbidden = {
    "onec_runtime.execution", "onec_runtime.session", "onec_runtime.worker_epf",
    "onec_runtime.performance_profile", "onec_runtime.bsl.module_catalog",
}
if sys.argv[1] == "assembly":
    forbidden.add("onec_runtime.bsl.language")
assert not forbidden.intersection(sys.modules), forbidden.intersection(sys.modules)
"""
    completed = subprocess.run(
        [sys.executable, "-c", script, package],
        cwd=WORKSPACE,
        text=True,
        capture_output=True,
    )
    assert completed.returncode == 0, completed.stderr


def test_import_scan_catches_constant_dynamic_imports() -> None:
    tree = ast.parse(
        """
importlib.import_module("parsergen.analysis")
import_module("win32com.client")
__import__("comtypes")
__import__(name="pythoncom")
"""
    )

    imported = {module for _, module in imported_modules(tree)}

    assert imported == {
        "parsergen.analysis",
        "win32com.client",
        "comtypes",
        "pythoncom",
    }
