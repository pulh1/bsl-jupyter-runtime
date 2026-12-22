"""Cell declarations for Worker tests, including the compiler's actual maps."""

from onec_runtime.bsl.compilation.cell.compiler import BslCompiler, CompiledCell, MethodDecl
from onec_runtime.bsl.source.artifacts import SourceRef, SourceUnitKind, source_sha256


def cell(text: str, unit: str, revision: int) -> tuple[MethodDecl, ...]:
    ref = SourceRef(SourceUnitKind.NOTEBOOK_CELL, unit, revision, source_sha256(text))
    result = BslCompiler().compile(text, ref)
    assert isinstance(result, CompiledCell), result.code
    return result.declarations
