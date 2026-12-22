"""Immutable publication facts and the distinct source views of one generation."""
from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from onec_runtime.bsl.compilation.assembly.layout import NotebookLayout, Placement
from onec_runtime.bsl.compilation.cell.compiled_cell import MethodDecl

from .composition import SelectedModule, WorkerComposition


@dataclass(frozen=True, slots=True, repr=False)
class Registration:
    name: str
    registration_name: str
    artifact_sha256: str
    temp_storage_url: str = field(repr=False)


@dataclass(frozen=True, slots=True, repr=False)
class Confirmation:
    composition: WorkerComposition
    layout: NotebookLayout | None
    root_key: str
    manifest_id: str
    registrations: tuple[Registration, ...]


@dataclass(frozen=True, slots=True, repr=False)
class WorkerGeneration:
    number: int
    composition: WorkerComposition
    layout: NotebookLayout | None
    root_key: str
    manifest_id: str
    target_id: UUID
    registrations: tuple[Registration, ...]


@dataclass(frozen=True, slots=True, eq=False)
class WorkerSnapshot:
    version: int
    generation: WorkerGeneration | None
    bindings: tuple[MethodDecl, ...] = field(repr=False)

    @property
    def modules(self) -> tuple[SelectedModule, ...]:
        return self.generation.composition.modules if self.generation else ()

    @property
    def layout(self) -> NotebookLayout | None:
        if self.generation is None:
            return None
        layout = self.generation.layout
        if layout is None or self.bindings is self.generation.composition.methods:
            return layout
        # Rebinding preserves every emitted slice. Only the author maps change.
        return NotebookLayout(layout.text, tuple(
            Placement(slot.start, method)
            for slot, method in zip(layout.placements, self.bindings, strict=True)
        ))


@dataclass(frozen=True, slots=True, eq=False)
class Pin:
    snapshot: WorkerSnapshot


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class ReleasePlan:
    pin: Pin
    version: int
    remaining: tuple[WorkerSnapshot, ...]
    remove_root: WorkerGeneration | None
