"""Immutable public results of static notebook compilation."""

from __future__ import annotations
from dataclasses import dataclass
from onec_runtime.bsl.source.artifacts import OriginalSource, SourceRef
from onec_runtime.bsl.source.coordinates import SourceSpan
from onec_runtime.bsl.source.mapping import MappedSource


@dataclass(frozen=True, slots=True, repr=False)
class FreeRootPlaceholder:
    name: str
    template_span: SourceSpan


@dataclass(frozen=True, slots=True, repr=False)
class CallPlaceholder:
    path: tuple[str, ...]
    template_span: SourceSpan


Placeholder = FreeRootPlaceholder | CallPlaceholder


@dataclass(frozen=True, slots=True, repr=False)
class MethodDecl:
    name: str
    source: OriginalSource
    executable: MappedSource

    def __post_init__(self) -> None:
        if self.executable.source_map.input_length != len(self.source.text):
            raise ValueError("method map must address its original source")


@dataclass(frozen=True, slots=True, repr=False)
class BodyTemplate:
    template: MappedSource
    placeholders: tuple[Placeholder, ...]
    requires_debug_context: bool
    potential_direct_write_roots: tuple[str, ...]

    def __post_init__(self) -> None:
        if type(self.placeholders) is not tuple or type(self.potential_direct_write_roots) is not tuple:
            raise ValueError("body metadata must be immutable tuples")
        if self.potential_direct_write_roots and not self.requires_debug_context:
            raise ValueError("direct frame writes require a frame")
        end = 0
        for placeholder in self.placeholders:
            span = placeholder.template_span
            if span.start < end or span.start == span.end or span.end > len(self.template.text):
                raise ValueError("placeholder is outside or overlaps the template")
            end = span.end


@dataclass(frozen=True, slots=True, repr=False)
class CompiledCell:
    visible: OriginalSource
    declarations: tuple[MethodDecl, ...]
    body: BodyTemplate | None

    def __post_init__(self) -> None:
        if type(self.declarations) is not tuple:
            raise ValueError("declarations must be immutable")
        if any(method.source is not self.visible for method in self.declarations):
            raise ValueError("methods must share the compiled source")
        if self.body is not None and self.body.template.source_map.input_length != len(self.visible.text):
            raise ValueError("body map must address its original source")

    @property
    def source_ref(self) -> SourceRef:
        return self.visible.ref


@dataclass(frozen=True, slots=True)
class CompilationDiagnostic:
    code: str
    message: str
    source_ref: SourceRef
    span: SourceSpan
    related_spans: tuple[SourceSpan, ...] = ()
