"""Final notebook module text and the position of each selected method."""

from dataclasses import dataclass, field

from onec_runtime.bsl.compilation.cell.compiled_cell import MethodDecl
from onec_runtime.bsl.source.coordinates import SourceSpan


@dataclass(frozen=True, slots=True)
class Placement:
    start: int
    method: MethodDecl

    @property
    def span(self) -> SourceSpan:
        return SourceSpan(self.start, self.start + len(self.method.executable.text))


@dataclass(frozen=True, slots=True)
class NotebookLayout:
    text: str = field(repr=False)
    placements: tuple[Placement, ...]


def assemble_notebook(
    methods: tuple[MethodDecl, ...], header: str, separator: str
) -> NotebookLayout:
    """Insert ready LF fragments verbatim. The header includes its final line break."""
    parts = [header]
    offset = len(header)
    placements = []
    for method in methods:
        if placements:
            parts.append(separator)
            offset += len(separator)
        placements.append(Placement(offset, method))
        parts.append(method.executable.text)
        offset += len(method.executable.text)
    return NotebookLayout("".join(parts), tuple(placements))
