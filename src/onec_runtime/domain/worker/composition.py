"""The complete logical graph selected for a single publication."""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from onec_runtime.bsl.compilation.cell.compiled_cell import MethodDecl
    from onec_runtime.bsl.compilation.module.compiled_module import CompiledModule


class ModuleOrigin(StrEnum):
    """How a common module entered the Worker composition.

    PROJECT requires a descriptor in the configuration project. TEMPORARY
    is supplied as BSL text for this session. Each generation records the
    origin of the revision it selected.
    """

    PROJECT = "project"
    TEMPORARY = "temporary"


@dataclass(frozen=True, slots=True, repr=False)
class SelectedModule:
    """The compiled revision and origin selected for one common module."""

    compiled: CompiledModule
    origin: ModuleOrigin

    @property
    def name(self) -> str:
        """Return the logical module name with the spelling of this revision."""
        return self.compiled.source.ref.unit_id


@dataclass(frozen=True, slots=True)
class DependencyTarget:
    """Receiver to assign to a dependency field when building the generation.

    The module named by ``source`` owns the field. ``name`` identifies either
    the selected Worker instance or the original configuration module.
    All calls through that field use the same receiver.
    """

    source: str
    field: str
    name: str
    kind: Literal["original", "overloaded"]


@dataclass(frozen=True, slots=True, repr=False)
class WorkerComposition:
    """Complete selection of notebook methods, common modules, exports and links.

    Each export pairs its owning module with a method name. The notebook
    module uses the reserved name ``Worker``. Wiring describes the entire
    generation, including links between unchanged modules.
    """

    methods: tuple[MethodDecl, ...]
    modules: tuple[SelectedModule, ...]
    exports: tuple[tuple[str, str], ...]
    wiring: tuple[DependencyTarget, ...]


def replace_modules(
    current: tuple[SelectedModule, ...], replacements: tuple[SelectedModule, ...],
) -> tuple[SelectedModule, ...]:
    """Merge revisions by case-insensitive name and retain all omitted modules.

    A project revision can replace a temporary experiment of the same name.
    Raise ValueError if a temporary module would replace a project revision,
    even when their source text is identical.
    """
    selected = {item.name.casefold(): item for item in current}
    for item in replacements:
        key = item.name.casefold()
        previous = selected.get(key)
        if (
            previous is not None
            and previous.origin == ModuleOrigin.PROJECT
            and item.origin == ModuleOrigin.TEMPORARY
        ):
            raise ValueError("cannot change module origin from project to temporary")
        selected[key] = item
    return tuple(selected.values())


def compose(
    methods: tuple[MethodDecl, ...], modules: tuple[SelectedModule, ...],
) -> WorkerComposition:
    """Choose a receiver for each compiled dependency using the full selection.

    A selected module takes precedence over its configuration original.
    Selecting all receivers before wiring supports cycles and self-references
    without recompiling callers or checking individual method exports.
    """
    ordered = tuple(sorted(modules, key=lambda item: item.name.casefold()))
    receivers = {module.name.casefold(): module.name for module in ordered}
    exports = [("Worker", method.name) for method in methods]
    wiring = []
    for module in ordered:
        exports.extend((module.name, name) for name in module.compiled.exports)
        for dependency in module.compiled.dependencies:
            receiver = receivers.get(dependency.name.casefold())
            wiring.append(DependencyTarget(
                module.name, dependency.field, receiver or dependency.name,
                "overloaded" if receiver is not None else "original",
            ))
    return WorkerComposition(methods, ordered, tuple(exports), tuple(wiring))
