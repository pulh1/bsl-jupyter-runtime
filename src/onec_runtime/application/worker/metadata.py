"""Project input required to prepare Worker modules."""

from typing import Protocol

from onec_runtime.bsl.source.artifacts import OriginalSource
from onec_runtime.domain.worker.metadata import MetadataSnapshot


class MetadataPort(Protocol):
    """Provide project sources and configuration facts for a session."""

    def read(self, path: str) -> OriginalSource:
        """Read a project file as a named, versioned module source."""
        ...

    def resolve(self, candidates: tuple[str, ...], required: tuple[str, ...],
                temporary: tuple[str, ...]) -> MetadataSnapshot:
        """Discover candidate names and require descriptors for project inputs.

        Raise PreparationError if a temporary name is occupied in the project,
        including by a module outside the active compilation profile.
        """
        ...
