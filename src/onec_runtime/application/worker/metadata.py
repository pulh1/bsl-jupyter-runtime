from typing import Protocol

from onec_runtime.bsl.source.artifacts import OriginalSource
from onec_runtime.domain.worker.metadata import MetadataSnapshot


class MetadataPort(Protocol):
    def read(self, path: str) -> OriginalSource: ...
    def resolve(self, candidates: tuple[str, ...], required: tuple[str, ...],
                temporary: tuple[str, ...]) -> MetadataSnapshot: ...
