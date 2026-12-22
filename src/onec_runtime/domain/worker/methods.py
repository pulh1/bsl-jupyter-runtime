"""Selection of notebook methods, independent of their physical placement."""
from dataclasses import dataclass

from onec_runtime.bsl.compilation.cell.compiled_cell import MethodDecl


@dataclass(frozen=True, slots=True)
class MethodDelta:
    added: tuple[MethodDecl, ...]
    replaced: tuple[MethodDecl, ...]
    bindings: tuple[MethodDecl, ...]

    @property
    def changed(self) -> bool:
        return bool(self.added or self.replaced)


def merge_methods(
    current: tuple[MethodDecl, ...], incoming: tuple[MethodDecl, ...],
) -> MethodDelta:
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
