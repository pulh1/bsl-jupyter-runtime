"""Project source coordinates within one Worker snapshot."""
from dataclasses import dataclass

from onec_runtime.bsl.compilation.assembly.coordinates import SourceContribution, project_layout
from onec_runtime.bsl.source.artifacts import OriginalSource, SourceRef
from onec_runtime.bsl.source.coordinates import LineIndex, SourceSpan
from onec_runtime.bsl.source.mapping import CopyHit, MappedSource, SyntheticHit
from onec_runtime.domain.worker.generation import WorkerSnapshot


@dataclass(frozen=True, slots=True)
class LineMapping:
    """A unique generated line or the reason a breakpoint cannot be bound."""

    generated_line: int | None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class SourceLine:
    """A physical line with its original revision and line when unambiguous."""

    physical_line: int
    source: SourceRef | None = None
    line: int | None = None


@dataclass(frozen=True, slots=True, repr=False)
class _Part:
    start: int
    source: OriginalSource
    executable: MappedSource


def _content(index: LineIndex, text: str, line: int) -> SourceSpan | None:
    """Exclude indentation and line breaks, including a final empty line."""
    span = index.line_range(line)
    raw = text[span.start:span.end]
    content = raw.strip(" \t\r\n")
    if not content:
        return None
    start = span.start + raw.index(content)
    return SourceSpan(start, start + len(content))


class Projection:
    """Resolve logical and generated lines within one source revision."""

    def __init__(self, view: WorkerSnapshot, name: str):
        self.parts: tuple[_Part, ...] = ()
        self.text = ""
        self.sources: dict[SourceRef, LineIndex] = {}
        registrations = view.generation.registrations if view.generation else ()
        self.registration = next(
            (item for item in registrations if item.name.casefold() == name), None,
        )
        self.layout = view.layout if name == "worker" else None
        if self.layout is not None:
            self.text = self.layout.text
            self.parts = tuple(
                _Part(p.start, p.method.source, p.method.executable)
                for p in self.layout.placements
            )
        elif name != "worker":
            for module in view.modules:
                if module.name.casefold() == name:
                    compiled = module.compiled
                    self.text = compiled.executable.text
                    self.parts = (_Part(0, compiled.source, compiled.executable),)
                    break
        self.index = LineIndex(self.text)

    def _index(self, source: OriginalSource) -> LineIndex:
        if source.ref not in self.sources:
            self.sources[source.ref] = LineIndex(source.text)
        return self.sources[source.ref]

    def author(self, line: int) -> SourceLine:
        """An observation of a physical line never establishes an author column."""
        if not self.parts:
            return SourceLine(line)
        span = _content(self.index, self.text, line)
        if span is None:
            return SourceLine(line)
        if self.layout is not None:
            parts = project_layout(self.layout, span)
            if len(parts) != 1 or not isinstance(parts[0], SourceContribution):
                return SourceLine(line)
            source, hits = parts[0].source, parts[0].projection
        else:
            module, = self.parts
            source, hits = module.source, module.executable.source_map.project(span)
        origins = set()
        index = self._index(source)
        for hit in hits:
            if not isinstance(hit, CopyHit):
                return SourceLine(line)
            origins.add(index.offset_to_line_column(hit.origin.start)[0])
            origins.add(index.offset_to_line_column(hit.origin.end - 1)[0])
        if len(origins) == 1:
            return SourceLine(line, source.ref, origins.pop())
        return SourceLine(line)

    def resolve(self, ref: SourceRef, line: int) -> LineMapping:
        """Accept a mapping only if it resolves back to the same author line."""
        if not self.parts:
            return LineMapping(None, "module_not_in_candidate")
        parts = tuple(p for p in self.parts if p.source.ref == ref)
        if not parts:
            return LineMapping(None, "source_identity_mismatch")
        source = parts[0].source
        try:
            span = _content(self._index(source), source.text, line)
        except ValueError:
            return LineMapping(None, "line_out_of_range")
        if span is None:
            return LineMapping(None, "unmapped_source_line")
        exact = set()
        synthetic = False
        for part in parts:
            for hit in part.executable.source_map.candidates(span):
                if isinstance(hit, CopyHit):
                    generated = hit.generated.shift(part.start)
                    exact.add(self.index.offset_to_line_column(generated.start)[0])
                    exact.add(self.index.offset_to_line_column(generated.end - 1)[0])
                elif isinstance(hit, SyntheticHit):
                    synthetic = True
        if not exact:
            return LineMapping(None, "synthetic_target" if synthetic else "unmapped_source_line")
        if len(exact) == 1:
            physical = exact.pop()
            if self.author(physical) == SourceLine(physical, ref, line):
                return LineMapping(physical)
        return LineMapping(None, "ambiguous_line_mapping")


def map_generated_line(view: WorkerSnapshot, module: str, line: int) -> SourceLine:
    """Look up a physical stop using the snapshot retained by the execution."""
    return Projection(view, module.casefold()).author(line)


def resolve_source_line(
    view: WorkerSnapshot, module: str, source: SourceRef, line: int,
) -> LineMapping:
    """Resolve a source breakpoint against a proposed or retained snapshot."""
    return Projection(view, module.casefold()).resolve(source, line)
