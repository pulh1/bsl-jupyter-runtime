"""Immutable public results of static notebook compilation."""

from __future__ import annotations
from dataclasses import dataclass
from onec_runtime.bsl.source.artifacts import OriginalSource, SourceRef
from onec_runtime.bsl.source.coordinates import SourceSpan
from onec_runtime.bsl.source.mapping import MappedSource


@dataclass(frozen=True, slots=True, repr=False)
class FreeRootPlaceholder:
    """A free `name` awaiting binding at `template_span` in the emitted body.

    The span covers the root identifier alone, leaving later steps intact.
    """

    name: str
    template_span: SourceSpan


@dataclass(frozen=True, slots=True, repr=False)
class CallPlaceholder:
    """A call or handler `path` to resolve as a unit when binding the body.

    `template_span` covers the name path in the emitted template, excluding
    arguments. A qualified path may refer to an object or a module.
    """

    path: tuple[str, ...]
    template_span: SourceSpan

    def __post_init__(self) -> None:
        if type(self.path) is not tuple or not self.path:
            raise ValueError("call path must be a nonempty tuple")
        if any(type(name) is not str or not name for name in self.path):
            raise ValueError("call path requires nonempty names")


Placeholder = FreeRootPlaceholder | CallPlaceholder


@dataclass(frozen=True, slots=True, repr=False)
class MethodDecl:
    """A method ready for placement, with its original spelling in `name`.

    `source` is the whole cell. `executable` contains only the emitted
    method and maps its local offsets directly to that cell.
    """

    name: str
    source: OriginalSource
    executable: MappedSource

    def __post_init__(self) -> None:
        if self.executable.source_map.input_length != len(self.source.text):
            raise ValueError("method map must address its original source")


@dataclass(frozen=True, slots=True, repr=False)
class BodyTemplate:
    """Statements prepared for binding against the execution environment.

    `template` maps to the full cell. Its ordered, disjoint `placeholders`
    use offsets in the template. `requires_debug_context` signals a frame
    dependency. `potential_direct_write_roots` names fields that the body
    may assign directly, regardless of which branches run.
    """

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
            if isinstance(placeholder, CallPlaceholder):
                # Binding uses these two spellings to locate the receiver and
                # method. Dots, comments and whitespace in between stay intact.
                path = placeholder.path
                text = self.template.text
                if (
                    not text.startswith(path[0], span.start, span.end)
                    or not text.endswith(path[-1], span.start, span.end)
                    or (len(path) == 1 and span.length != len(path[0]))
                ):
                    raise ValueError("call path does not match the template")
            end = span.end


@dataclass(frozen=True, slots=True, repr=False)
class CompiledCell:
    """Successful static compilation of one `visible` source revision.

    `declarations` contains the methods in source order. `body` is absent
    for empty cells and cells containing only method declarations.
    """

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
    """One failure identified by `code` with a source-independent `message`.

    `span` marks the error in `source_ref` and can be empty at a parser
    position. `related_spans` refer to the same revision, for example the
    first declaration of a duplicate method.
    """

    code: str
    message: str
    source_ref: SourceRef
    span: SourceSpan
    related_spans: tuple[SourceSpan, ...] = ()
