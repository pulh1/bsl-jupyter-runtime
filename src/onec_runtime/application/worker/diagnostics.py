"""Map an observed compilation location before discarding a rejected candidate."""
from dataclasses import dataclass, field

from onec_runtime.bsl.compilation.assembly.coordinates import (
    Contribution, SourceContribution, project_layout,
)
from onec_runtime.bsl.compilation.module.compiled_module import CompiledModule
from onec_runtime.bsl.source.artifacts import SourceRef
from onec_runtime.bsl.source.coordinates import LineIndex, SourceSpan

from .artifacts import PublicationArtifacts
from .ports import CompilationFailure


@dataclass(frozen=True, slots=True, repr=False)
class CompilationDiagnostic:
    """Generated coordinates and any original source spans found in the candidate.

    A missing or unmappable position leaves the contributions empty.
    """

    module: str
    line: int | None
    column: int | None
    source_ref: SourceRef | None
    contributions: tuple[Contribution, ...] = field(repr=False)


def project_failure(artifacts: PublicationArtifacts, failure: CompilationFailure) -> CompilationDiagnostic:
    """Map a target error through the rejected candidate's own source maps."""
    item = next(m for m in artifacts.modules if m.name == failure.module)
    code = item.code
    ref = code.source.ref if isinstance(code, CompiledModule) else None
    line, column = failure.line, failure.column
    parts: tuple[Contribution, ...] = ()
    if line is not None and column is not None:
        try:
            position = LineIndex(item.text).line_column_to_offset(line, column)
        except ValueError:
            # Keep the platform coordinates; do not guess a nearby position.
            position = None
        if position is not None and position < len(item.text):
            span = SourceSpan(position, position + 1)
            if isinstance(code, CompiledModule):
                parts = (SourceContribution(span, code.source, code.executable.source_map.project(span)),)
            else:
                parts = project_layout(code, span)
                if len(parts) == 1 and isinstance(parts[0], SourceContribution):
                    ref = parts[0].source.ref
    return CompilationDiagnostic(failure.module, line, column, ref, parts)
