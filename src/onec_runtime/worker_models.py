"""Public Worker values shared by module callers and the publication use case."""
from dataclasses import dataclass

from onec_runtime.bsl.source.artifacts import OriginalSource


@dataclass(frozen=True, slots=True, repr=False)
class WorkerModuleUnit:
    """One project revision. Its SourceRef owns the name, kind and version."""

    source: OriginalSource

    @property
    def logical_name(self) -> str:
        return self.source.ref.unit_id

    @property
    def revision(self) -> int:
        return self.source.ref.revision


@dataclass(frozen=True, slots=True, eq=False)
class WorkerGenerationHandle:
    """Only the actual object returned by the owner can release the API hold."""

    runtime_generation: int
    context_generation: int
    generation: int
    manifest_sha256: str
