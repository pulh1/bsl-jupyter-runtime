"""The complete logical graph selected for a single publication."""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from onec_runtime.bsl.compilation.cell.compiled_cell import MethodDecl
    from onec_runtime.bsl.compilation.module.compiled_module import CompiledModule


class ModuleOrigin(StrEnum):
    PROJECT = "project"
    TEMPORARY = "temporary"


@dataclass(frozen=True, slots=True, repr=False)
class SelectedModule:
    compiled: CompiledModule
    origin: ModuleOrigin

    @property
    def name(self) -> str:
        return self.compiled.source.ref.unit_id


@dataclass(frozen=True, slots=True)
class DependencyTarget:
    source: str
    field: str
    name: str
    kind: Literal["original", "overloaded"]


@dataclass(frozen=True, slots=True, repr=False)
class WorkerComposition:
    methods: tuple[MethodDecl, ...]
    modules: tuple[SelectedModule, ...]
    exports: tuple[tuple[str, str], ...]
    wiring: tuple[DependencyTarget, ...]


def replace_modules(
    current: tuple[SelectedModule, ...], replacements: tuple[SelectedModule, ...],
) -> tuple[SelectedModule, ...]:
    selected = {item.name.casefold(): item for item in current}
    for item in replacements:
        key = item.name.casefold()
        previous = selected.get(key)
        if previous is not None and previous.origin != item.origin:
            raise ValueError("worker module origin cannot change")
        selected[key] = item
    return tuple(selected.values())


def compose(
    methods: tuple[MethodDecl, ...], modules: tuple[SelectedModule, ...],
) -> WorkerComposition:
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
