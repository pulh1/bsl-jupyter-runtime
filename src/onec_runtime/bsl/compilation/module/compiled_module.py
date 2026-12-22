"""Static common module contracts shared with generation planning."""

from dataclasses import dataclass

from onec_runtime.bsl.source.artifacts import OriginalSource, SourceRef
from onec_runtime.bsl.source.coordinates import SourceSpan
from onec_runtime.bsl.source.mapping import MappedSource


@dataclass(frozen=True, slots=True, repr=False)
class ModuleInfo:
    """A non-global module already known to be available on the server."""

    name: str
    scope: str


@dataclass(frozen=True, slots=True, repr=False)
class Dependency:
    name: str
    field: str


@dataclass(frozen=True, slots=True, repr=False)
class CompiledModule:
    source: OriginalSource
    executable: MappedSource
    exports: tuple[str, ...]
    dependencies: tuple[Dependency, ...]


@dataclass(frozen=True, slots=True)
class ModuleDiagnostic:
    code: str
    source_ref: SourceRef
    span: SourceSpan
