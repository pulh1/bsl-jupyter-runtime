"""The two Worker inputs share one catalog and one publication protocol."""
from __future__ import annotations

from uuid import UUID

from onec_runtime.bsl.compilation.cell.compiled_cell import MethodDecl
from onec_runtime.domain.worker.catalog import CatalogError, CatalogStatus, WorkerCatalog
from onec_runtime.domain.worker.composition import WorkerComposition, compose
from onec_runtime.domain.worker.generation import Pin, WorkerSnapshot
from onec_runtime.worker_models import WorkerGenerationHandle, WorkerModuleUnit

from .artifacts import PackPort, build_artifacts
from .inputs import ModuleInput, PreparationError, RevisionSource
from .metadata import MetadataPort
from .ports import Evidence, PointsPort, PublicationPort
from .preparation import prepare_modules
from .publication import PublicationResult, Publisher
from .release import ReleaseResult, Releaser


class WorkerService:
    def __init__(
        self, session_id: UUID, metadata: MetadataPort | None, revisions: RevisionSource,
        packer: PackPort, header: str, *, runtime_generation: int = 1,
        context_generation: int = 1,
    ):
        self._catalog = WorkerCatalog(session_id)
        self._publisher = Publisher(self._catalog)
        self._releaser = Releaser(self._catalog)
        self._metadata = metadata
        self._revisions = revisions
        self._packer = packer
        self._header = header
        self._runtime_generation = runtime_generation
        self._context_generation = context_generation

    def snapshot(self) -> WorkerSnapshot:
        return self._catalog.snapshot()

    def status(self) -> CatalogStatus:
        return self._catalog.status()

    def retain(self, snapshot: WorkerSnapshot | None = None) -> Pin:
        return self._catalog.retain(snapshot)

    def release(self, pin: Pin, *, target: PublicationPort, points: PointsPort) -> ReleaseResult:
        return self._releaser.release(pin, target=target, points=points)

    def release_handle(self, handle: WorkerGenerationHandle, *,
                       target: PublicationPort, points: PointsPort) -> ReleaseResult:
        return self._releaser.release_handle(handle, target=target, points=points)

    def reconcile(self, attempt_id: UUID, evidence: Evidence | None = None
                  ) -> PublicationResult | ReleaseResult:
        if self._catalog.status().releasing:
            return self._releaser.reconcile(attempt_id, evidence)
        return self._publisher.reconcile(attempt_id, evidence)

    def publish_methods(self, declarations: tuple[MethodDecl, ...], *,
                        target: PublicationPort, points: PointsPort) -> PublicationResult:
        try:
            snapshot = self.snapshot()
            delta = self._catalog.plan_methods(snapshot, declarations)
            if not delta.changed:
                current = self._catalog.rebind(snapshot.version, delta)
                return PublicationResult("unchanged", current)
        except CatalogError:
            return PublicationResult("rejected", diagnostic="stale_or_busy")
        composition = compose(delta.bindings, snapshot.modules)
        return self._publish(snapshot, composition, target, points, "strict", modules=False)

    def load_path(self, path: str, *, target: PublicationPort, points: PointsPort,
                  policy: str = "strict") -> PublicationResult:
        if self._metadata is None:
            return PublicationResult("rejected", diagnostic="project_required")
        try:
            source = self._metadata.read(path)
        except PreparationError as error:
            return PublicationResult("rejected", diagnostic=error.code)
        return self.load_modules((source,), target=target, points=points, policy=policy)

    def load_modules(self, sources: tuple[ModuleInput | WorkerModuleUnit, ...], *,
                     target: PublicationPort, points: PointsPort,
                     policy: str = "strict") -> PublicationResult:
        if policy not in ("strict", "reset_incompatible"):
            return PublicationResult("rejected", diagnostic="invalid_reload_policy")
        if not isinstance(sources, tuple):
            return PublicationResult("rejected", diagnostic="invalid_module_packet")
        packet = tuple(s.source if isinstance(s, WorkerModuleUnit) else s for s in sources)
        try:
            snapshot = self.snapshot()
            composition = prepare_modules(
                snapshot, packet, self._metadata, self._catalog, self._revisions,
            )
        except CatalogError:
            return PublicationResult("rejected", diagnostic="stale_or_busy")
        except PreparationError as error:
            return PublicationResult("rejected", diagnostic=error.diagnostic or error.code)
        return self._publish(snapshot, composition, target, points, policy, modules=True)

    def _make_handle(self, generation: int, manifest: str) -> WorkerGenerationHandle:
        return WorkerGenerationHandle(
            self._runtime_generation, self._context_generation, generation, manifest,
        )

    def _publish(self, snapshot: WorkerSnapshot, composition: WorkerComposition,
                 target: PublicationPort, points: PointsPort, policy: str,
                 *, modules: bool) -> PublicationResult:
        try:
            artifacts = build_artifacts(snapshot, composition, self._packer, self._header)
        except Exception:
            return PublicationResult("rejected", diagnostic="packaging_failed")
        return self._publisher.publish(
            snapshot, composition, artifacts, target=target, points=points, policy=policy,
            make_handle=self._make_handle if modules else None,
        )
