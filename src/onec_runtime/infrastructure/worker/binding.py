"""Bind a single Worker catalog and registration store to a live service loop."""
from __future__ import annotations

from typing import Protocol
from uuid import UUID

from onec_runtime.application.debugger.models import FrameAddress
from onec_runtime.application.debugger.ports import DebuggerPort
from onec_runtime.application.worker.artifacts import PackPort
from onec_runtime.application.worker.inputs import RevisionSource
from onec_runtime.application.worker.metadata import MetadataPort
from onec_runtime.application.worker.ports import PointsPort
from onec_runtime.application.worker.service import BoundWorker, WorkerService

from .registrations import RegistrationStore
from .target import TargetAdapter


class WorkerAccess(Protocol):
    """Execution has selected a service frame and the command's revocable ports."""

    debugger: DebuggerPort
    frame: FrameAddress
    points: PointsPort

    def require_valid(self) -> None:
        """Raise when this command can no longer use the placement."""
        ...


class PlacementOwner(Protocol):
    """Resolve only commands belonging to the original service loop."""

    def resolve(self, access: object) -> WorkerAccess: ...


class WorkerBinding:
    """One placement, shared by all commands proven to use the same context."""

    def __init__(
        self, owner: PlacementOwner, placement_id: UUID, *, metadata: MetadataPort | None,
        revisions: RevisionSource, packer: PackPort, header: str, runtime_generation: int = 1,
        context_generation: int = 1,
    ):
        self._owner = owner
        self._store = RegistrationStore(placement_id)
        self._service = WorkerService(
            metadata, revisions, packer, header, runtime_generation=runtime_generation,
            context_generation=context_generation,
        )

    def for_command(self, access: object) -> BoundWorker:
        """Reject unrelated access before exposing even a local catalog operation."""
        command = self._owner.resolve(access)
        target = TargetAdapter(self._store, command.debugger, command.frame)
        return BoundWorker(self._service, command, target)
