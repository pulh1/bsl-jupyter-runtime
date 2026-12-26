"""Bind exact packed text to the selected author revisions for one attempt."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from onec_runtime.bsl.compilation.assembly.layout import NotebookLayout, assemble_notebook
from onec_runtime.bsl.compilation.module.compiled_module import CompiledModule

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
    code: CompiledModule | NotebookLayout
    packed: PackedEpf

    @property
    def text(self) -> str:
        """Return the exact generated text whose coordinates the packer preserved."""
        return self.code.executable.text if isinstance(self.code, CompiledModule) else self.code.text


@dataclass(frozen=True, slots=True)
class PublicationArtifacts:
    """All artifacts for one candidate, with a layout when notebook methods exist."""

    modules: tuple[ModuleArtifact, ...]

    @property
    def layout(self) -> NotebookLayout | None:
        """Use the same notebook layout for diagnostics and generation publication."""
        return next((m.code for m in self.modules if isinstance(m.code, NotebookLayout)), None)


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
        modules.append(ModuleArtifact("Worker", layout, packer.pack(layout.text)))
    for module in composition.modules:
        code = module.compiled
        modules.append(ModuleArtifact(module.name, code, packer.pack(code.executable.text)))
    return PublicationArtifacts(tuple(modules))
