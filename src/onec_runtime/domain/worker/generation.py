"""Immutable publication facts and the distinct source views of one generation."""
from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from onec_runtime.bsl.compilation.assembly.layout import NotebookLayout, Placement
from onec_runtime.bsl.compilation.cell.compiled_cell import MethodDecl

from .composition import SelectedModule, WorkerComposition


@dataclass(frozen=True, slots=True, repr=False)
class Registration:
    """A confirmed EPF registration on the generation's target.

    The logical module name links the artifact to the composition. The
    target registration and storage location can outlive a single root.
    """

    name: str
    registration_name: str
    artifact_sha256: str
    temp_storage_url: str = field(repr=False)


@dataclass(frozen=True, slots=True, repr=False)
class Confirmation:
    """Facts the catalog needs to record a confirmed switch of the active root.

    The open attempt supplies the generation number and target identity.
    """

    composition: WorkerComposition
    layout: NotebookLayout | None
    root_key: str
    manifest_id: str
    registrations: tuple[Registration, ...]


@dataclass(frozen=True, slots=True, repr=False)
class WorkerGeneration:
    """One complete publication on a specific target.

    The composition and layout preserve the declarations used at publication.
    Later source-only edits produce new snapshots of this same generation.
    """

    number: int
    composition: WorkerComposition
    layout: NotebookLayout | None
    root_key: str
    manifest_id: str
    target_id: UUID
    registrations: tuple[Registration, ...]


@dataclass(frozen=True, slots=True, eq=False)
class WorkerSnapshot:
    """A versioned view of a generation with its current notebook source bindings.

    Before the first publication, ``generation`` is None. The snapshot version
    advances on publication and on changes to source bindings, so two views
    of the same generation can map a position to different cell revisions.
    """

    version: int
    generation: WorkerGeneration | None
    bindings: tuple[MethodDecl, ...] = field(repr=False)

    @property
    def modules(self) -> tuple[SelectedModule, ...]:
        """Return the selected common modules, or an empty tuple before publication."""
        return self.generation.composition.modules if self.generation else ()

    @property
    def layout(self) -> NotebookLayout | None:
        """Pair the published text and offsets with this snapshot's method maps.

        Return None when the snapshot has no notebook module. A generation
        containing only common modules is valid.
        """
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
    """One independent hold on an exact snapshot and its generation's root.

    Two holds on the same snapshot can be released independently by identity.
    """

    snapshot: WorkerSnapshot


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class ReleasePlan:
    """The effect of removing one hold at a given version of the pin set.

    ``remaining`` includes the current snapshot and all other retained views.
    ``remove_root`` identifies the generation only when no such view uses it.
    """

    pin: Pin
    version: int
    remaining: tuple[WorkerSnapshot, ...]
    remove_root: WorkerGeneration | None
