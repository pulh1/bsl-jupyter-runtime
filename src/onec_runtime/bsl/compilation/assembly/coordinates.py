"""Project physical Worker ranges through independently mapped methods."""

from dataclasses import dataclass

from onec_runtime.bsl.compilation.assembly.layout import NotebookLayout, Placement
from onec_runtime.bsl.source.artifacts import OriginalSource
from onec_runtime.bsl.source.coordinates import SourceSpan
from onec_runtime.bsl.source.mapping import ProjectionResult


@dataclass(frozen=True, slots=True)
class ServiceContribution:
    """A header or separator range without an author source."""

    span: SourceSpan


@dataclass(frozen=True, slots=True)
class SourceContribution:
    """A generated range paired with its exact revision and local projection."""

    span: SourceSpan
    source: OriginalSource
    projection: ProjectionResult[SourceSpan]


type Contribution = ServiceContribution | SourceContribution


def project_method(placement: Placement, span: SourceSpan) -> ProjectionResult[SourceSpan]:
    """Project a Worker span contained in the placement into its original cell."""
    return placement.method.executable.source_map.project(span.shift(-placement.start))


def project_layout(layout: NotebookLayout, span: SourceSpan) -> tuple[Contribution, ...]:
    """Partition a Worker query, preserving header and separator ranges in order."""
    if not span.length or span.end > len(layout.text):
        raise ValueError("expected a nonempty span within the Worker module")
    parts: list[Contribution] = []
    cursor = span.start
    for placement in layout.placements:
        if placement.start >= span.end:
            break
        overlap = placement.span.intersect(span)
        if overlap is None:
            continue
        if cursor < overlap.start:
            parts.append(ServiceContribution(SourceSpan(cursor, overlap.start)))
        parts.append(
            SourceContribution(overlap, placement.method.source, project_method(placement, overlap))
        )
        cursor = overlap.end
    if cursor < span.end:
        parts.append(ServiceContribution(SourceSpan(cursor, span.end)))
    return tuple(parts)
