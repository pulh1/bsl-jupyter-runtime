"""Public Worker values shared by module callers and the publication use case."""
from dataclasses import dataclass

from onec_runtime.bsl.source.artifacts import OriginalSource


@dataclass(frozen=True, slots=True, repr=False)
class WorkerModuleUnit:
    """One project revision. Its SourceRef owns the name, kind and version."""

    source: OriginalSource

    @property
    def logical_name(self) -> str:
        """Return the common module name recorded in the source reference."""
        return self.source.ref.unit_id

    @property
    def revision(self) -> int:
        """Return the author's source revision independently of the generation number."""
        return self.source.ref.revision


@dataclass(frozen=True, slots=True, eq=False)
class WorkerGenerationHandle:
    """Identity of the API hold returned by a successful module publication.

    Pass this exact object to ``release_handle``. The next confirmed root
    switch retires it. Use ``retain`` to keep a snapshot across switches.
    """

    runtime_generation: int
    context_generation: int
    generation: int
    manifest_sha256: str
