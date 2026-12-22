"""Selection of notebook methods, independent of their physical placement."""
from dataclasses import dataclass

from onec_runtime.bsl.compilation.cell.compiled_cell import MethodDecl


@dataclass(frozen=True, slots=True)
class MethodDelta:
    """Executable changes and the complete ordered set of source bindings.

    A declaration with identical executable text can update its binding
    without appearing in either ``added`` or ``replaced``.
    """

    added: tuple[MethodDecl, ...]
    replaced: tuple[MethodDecl, ...]
    bindings: tuple[MethodDecl, ...]

    @property
    def changed(self) -> bool:
        """Return whether the notebook module needs a new publication."""
        return bool(self.added or self.replaced)


def merge_methods(
    current: tuple[MethodDecl, ...], incoming: tuple[MethodDecl, ...],
) -> MethodDelta:
    """Merge declarations by case-insensitive name, comparing exact emitted text.

    Existing names keep their positions, new names append in input order,
    and omitted names remain selected. Each incoming declaration supplies
    the latest source map even when the executable text stays the same.
    """
    selected = {m.name.casefold(): m for m in current}
    added, replaced = [], []
    for method in incoming:
        key = method.name.casefold()
        previous = selected.get(key)
        if previous is None:
            added.append(method)
        elif previous.executable.text != method.executable.text:
            replaced.append(method)
        # A map-only edit also replaces the binding, preserving the original slot.
        selected[key] = method
    return MethodDelta(tuple(added), tuple(replaced), tuple(selected.values()))
