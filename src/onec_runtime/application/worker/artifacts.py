"""Bind exact packed text to the selected author revisions for one attempt."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from onec_runtime.bsl.compilation.assembly.layout import (
    NotebookLayout,
    Placement,
    assemble_notebook,
)
from onec_runtime.bsl.source.artifacts import OriginalSource
from onec_runtime.bsl.source.mapping import SourceMap

if TYPE_CHECKING:
    from onec_runtime.domain.worker.composition import WorkerComposition
    from onec_runtime.domain.worker.generation import WorkerSnapshot


@dataclass(frozen=True, slots=True)
class PackedEpf:
    """Reusable EPF bytes and the digest of those exact bytes."""

    payload: bytes = field(repr=False)
    sha256: str


class PackPort(Protocol):
    """Package generated BSL while preserving its source coordinates."""

    def pack(self, text: str) -> PackedEpf:
        """Return a verified EPF containing the supplied module text verbatim."""
        ...


@dataclass(frozen=True, slots=True, repr=False)
class ModuleArtifact:
    """One named EPF with the source mapping for this publication.

    Common modules carry a single source and map. The notebook module
    carries placements for declarations that may come from different cells.
    """

    name: str
    text: str
    packed: PackedEpf
    source: OriginalSource | None = None
    source_map: SourceMap | None = None
    placements: tuple[Placement, ...] = ()


@dataclass(frozen=True, slots=True)
class PublicationArtifacts:
    """All artifacts for one candidate, with a layout when notebook methods exist."""

    layout: NotebookLayout | None
    modules: tuple[ModuleArtifact, ...]


def build_artifacts(
    snapshot: WorkerSnapshot, composition: WorkerComposition, packer: PackPort, header: str
) -> PublicationArtifacts:
    """Bind reusable EPF bytes to the candidate's exact sources and method placements."""
    layout = None
    modules = []
    if composition.methods:
        # A module-only plan keeps the snapshot's tuple, including any local rebind.
        if composition.methods is snapshot.bindings:
            layout = snapshot.layout
        if layout is None or layout.text[:layout.placements[0].start] != header:
            layout = assemble_notebook(composition.methods, header, "\n")
        modules.append(ModuleArtifact(
            "Worker", layout.text, packer.pack(layout.text), placements=layout.placements
        ))
    for module in composition.modules:
        executable = module.compiled.executable
        modules.append(ModuleArtifact(
            module.name, executable.text, packer.pack(executable.text),
            source=module.compiled.source, source_map=executable.source_map,
        ))
    return PublicationArtifacts(layout, tuple(modules))
