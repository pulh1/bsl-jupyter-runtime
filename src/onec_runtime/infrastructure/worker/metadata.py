"""Designer and EDT source access for an explicitly configured project."""
from onec_runtime.application.worker.inputs import PreparationError, RevisionSource
from onec_runtime.bsl.compilation.module.compiled_module import ModuleInfo
from onec_runtime.bsl.module_catalog import SessionCommonModuleCatalog
from onec_runtime.bsl.source.artifacts import OriginalSource, SourceRef, SourceUnitKind, source_sha256
from onec_runtime.domain.worker.metadata import MetadataSnapshot
from onec_runtime.errors import ProtocolError


class ProjectMetadata:
    def __init__(self, catalog: SessionCommonModuleCatalog, revisions: RevisionSource):
        self._catalog = catalog
        self._revisions = revisions

    def read(self, path: str) -> OriginalSource:
        try:
            name, text = self._catalog.read_worker_module_source(path)
        except (ProtocolError, OSError, ValueError):
            raise PreparationError("project_source_unavailable") from None
        ref = SourceRef(SourceUnitKind.MODULE, name, self._revisions.next(name), source_sha256(text))
        return OriginalSource(ref, text)

    def resolve(self, candidates: tuple[str, ...], required: tuple[str, ...],
                temporary: tuple[str, ...]) -> MetadataSnapshot:
        try:
            facts = self._catalog.observe_worker_names(candidates, required, temporary)
        except (ProtocolError, OSError, ValueError):
            raise PreparationError("project_metadata_unavailable") from None
        return MetadataSnapshot(facts.profile, facts.revision, tuple(
            ModuleInfo(info.canonical_name, info.scope.value) for info in facts.modules
        ))
