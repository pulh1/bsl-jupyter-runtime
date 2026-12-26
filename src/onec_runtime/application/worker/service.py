"""The two Worker inputs share one catalog and one publication protocol."""
from __future__ import annotations

from typing import Protocol
from uuid import UUID

from onec_runtime.bsl.compilation.cell.compiled_cell import MethodDecl
from onec_runtime.domain.worker.catalog import CatalogError, CatalogStatus, WorkerCatalog
from onec_runtime.domain.worker.composition import WorkerComposition, compose
from onec_runtime.domain.worker.generation import Pin, WorkerSnapshot
from onec_runtime.worker_models import WorkerGenerationHandle, WorkerModuleUnit

from .artifacts import PackPort, build_artifacts
from .inputs import ModuleInput, PreparationError, RevisionSource
from .metadata import MetadataPort
from .ports import PointsPort, PublicationPort
from .preparation import prepare_modules
from .publication import PublicationResult, Publisher
from .release import ReleaseResult, Releaser


class WorkerService:
    """Manage notebook methods and common modules through one catalog per session.

    The placement binding owns this service. Its command view supplies ports
    only while an operation runs, including when settling cleanup obligations.
    """

    def __init__(
        self, metadata: MetadataPort | None, revisions: RevisionSource,
        packer: PackPort, header: str, *, runtime_generation: int = 1,
        context_generation: int = 1,
    ):
        """Create an empty Worker with the session's source and packaging services.

        Project metadata is optional for notebooks and temporary modules.
        Share the revision source with the project reader when one is present.
        The runtime and context generation numbers identify returned API handles.
        """
        self._catalog = WorkerCatalog()
        self._publisher = Publisher(self._catalog)
        self._releaser = Releaser(self._catalog)
        self._metadata = metadata
        self._revisions = revisions
        self._packer = packer
        self._header = header
        self._runtime_generation = runtime_generation
        self._context_generation = context_generation

    def snapshot(self) -> WorkerSnapshot:
        """Return the current view or raise CatalogError while a transition is pending."""
        return self._catalog.snapshot()

    def status(self) -> CatalogStatus:
        """Inspect publication and release state even when snapshot access is blocked."""
        return self._catalog.status()

    def retain(self, snapshot: WorkerSnapshot | None = None) -> Pin:
        """Keep the current or an already held snapshot alive across root switches.

        Release each returned pin separately. Passing an unavailable view or
        calling before the first publication raises CatalogError.
        """
        return self._catalog.retain(snapshot)

    def _release(self, pin: Pin, *, target: PublicationPort, points: PointsPort) -> ReleaseResult:
        """Release an independent pin on its original target.

        The last hold on an inactive root can require breakpoint updates and
        root removal. Use the returned operation ID to settle unfinished work.
        """
        return self._releaser.release(pin, target=target, points=points)

    def _release_handle(self, handle: WorkerGenerationHandle, *,
                        target: PublicationPort, points: PointsPort) -> ReleaseResult:
        """Release the API hold without changing the active generation or other pins.

        Supply the exact handle returned by the current module publication.
        A stale, copied or already released handle raises CatalogError.
        """
        return self._releaser.release_handle(handle, target=target, points=points)

    def _reconcile(self, attempt_id: UUID, *, target: PublicationPort,
                   points: PointsPort) -> PublicationResult | ReleaseResult:
        """Resume local work or cleanup proven to have had no effect."""
        if self._catalog.status().releasing:
            return self._releaser.reconcile(attempt_id, target=target, points=points)
        return self._publisher.reconcile(attempt_id, target=target, points=points)

    def _publish_methods(self, declarations: tuple[MethodDecl, ...], *,
                         target: PublicationPort, points: PointsPort) -> PublicationResult:
        """Merge compiled cell declarations into the notebook by method name.

        An empty input returns ``unchanged`` locally. A map-only edit first
        reconciles the breakpoint bindings for the proposed and held views.
        Executable changes publish the full composition under the strict
        breakpoint policy.
        """
        try:
            snapshot = self.snapshot()
            delta = self._catalog.plan_methods(snapshot, declarations)
            if not delta.changed:
                return self._publisher.rebind(snapshot, delta, points=points)
        except CatalogError:
            return PublicationResult("rejected", diagnostic="stale_or_busy")
        composition = compose(delta.bindings, snapshot.modules)
        return self._publish(snapshot, composition, target, points, "strict", modules=False)

    def _load_path(self, path: str, *, target: PublicationPort, points: PointsPort,
                   policy: str = "strict") -> PublicationResult:
        """Read a project module from its BSL file and publish it via ``load_modules``.

        A missing project or an unreadable source rejects the request locally.
        """
        if self._metadata is None:
            return PublicationResult("rejected", diagnostic="project_required")
        try:
            source = self._metadata.read(path)
        except PreparationError as error:
            return PublicationResult("rejected", diagnostic=error.code)
        return self._load_modules((source,), target=target, points=points, policy=policy)

    def _load_modules(self, sources: tuple[ModuleInput | WorkerModuleUnit, ...], *,
                      target: PublicationPort, points: PointsPort,
                      policy: str = "strict") -> PublicationResult:
        """Publish a nonempty tuple of project and temporary modules as one change.

        Project revisions require metadata. Use ``TemporaryModule`` for text
        without project files. To adopt a saved experiment, explicitly load
        the project revision under the same name. The reverse transition is
        forbidden. Omitted modules stay selected on successful publication.

        With ``strict``, an incompatible enabled breakpoint blocks publication.
        With ``reset_incompatible``, a successful publication removes incompatible
        definitions, including disabled ones. Success returns an API handle.
        """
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


class CommandScope(Protocol):
    """Lifetime of a command's granted Worker resources."""

    @property
    def points(self) -> PointsPort:
        """Access the command's breakpoint coordinator without replacing it."""
        ...

    def require_valid(self) -> None:
        """Reject use after the grant expires."""
        ...


class BoundWorker:
    """Command view of the service, including local operations and outstanding cleanup."""

    def __init__(self, service: WorkerService, command: CommandScope, target: PublicationPort):
        self._service = service
        self._command = command
        self._port = target

    def _target(self) -> PublicationPort:
        self._command.require_valid()
        return self._port

    def snapshot(self) -> WorkerSnapshot:
        """Read the current confirmed generation and its maps."""
        self._command.require_valid()
        return self._service.snapshot()

    def status(self) -> CatalogStatus:
        """Read the last known publication and release facts."""
        self._command.require_valid()
        return self._service.status()

    def retain(self, snapshot: WorkerSnapshot | None = None) -> Pin:
        """Retain this snapshot independently of the current command."""
        self._command.require_valid()
        return self._service.retain(snapshot)

    def publish_methods(self, declarations: tuple[MethodDecl, ...]) -> PublicationResult:
        """Publish declarations or change only their source bindings."""
        return self._service._publish_methods(
            declarations, target=self._target(), points=self._command.points,
        )

    def load_modules(self, sources: tuple[ModuleInput | WorkerModuleUnit, ...], *,
                     policy: str = "strict") -> PublicationResult:
        """Select modules from compiled or temporary sources."""
        return self._service._load_modules(
            sources, policy=policy, target=self._target(), points=self._command.points,
        )

    def load_path(self, path: str, *, policy: str = "strict") -> PublicationResult:
        """Select a module from the attached project."""
        return self._service._load_path(
            path, policy=policy, target=self._target(), points=self._command.points,
        )

    def release(self, pin: Pin) -> ReleaseResult:
        """Release one hold when its consumer has finished."""
        return self._service._release(pin, target=self._target(), points=self._command.points)

    def release_handle(self, handle: WorkerGenerationHandle) -> ReleaseResult:
        """Release the matching module API handle."""
        return self._service._release_handle(
            handle, target=self._target(), points=self._command.points,
        )

    def reconcile(self, attempt_id: UUID) -> PublicationResult | ReleaseResult:
        """Finish local work or confirmed cleanup with current access."""
        return self._service._reconcile(
            attempt_id, target=self._target(), points=self._command.points,
        )
