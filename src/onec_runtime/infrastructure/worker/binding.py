"""Bind a single Worker catalog and registration store to a live service loop."""
from __future__ import annotations

from typing import Protocol
from uuid import UUID

from onec_runtime.application.worker.artifacts import PackPort
from onec_runtime.application.worker.inputs import RevisionSource
from onec_runtime.application.worker.metadata import MetadataPort
from onec_runtime.application.worker.service import BoundWorker, CommandScope, WorkerService

from .registrations import RegistrationStore
from .stage import ServiceEvaluation
from .target import TargetAdapter


class WorkerAccess(CommandScope, Protocol):
    """Execution has selected a service frame and the command's revocable ports."""

    @property
    def evaluate_service(self) -> ServiceEvaluation:
        """Return the evaluation operation bound to this command's service frame."""
        ...


class PlacementOwner[Access](Protocol):
    """Resolve only commands belonging to the original service loop."""

    def resolve(self, access: Access) -> WorkerAccess:
        """Resolve the Worker operations available to the presented command."""
        ...


class WorkerBinding[Access]:
    """One placement, shared by all commands proven to use the same context."""

    def __init__(
        self, owner: PlacementOwner[Access], placement_id: UUID, *, metadata: MetadataPort | None,
        revisions: RevisionSource, packer: PackPort, header: str, runtime_generation: int = 1,
        context_generation: int = 1,
    ):
        self._owner = owner
        self._store = RegistrationStore(placement_id)
        self._service = WorkerService(
            metadata, revisions, packer, header, runtime_generation=runtime_generation,
            context_generation=context_generation,
        )

    def for_command(self, access: Access) -> BoundWorker:
        """Reject unrelated access before exposing even a local catalog operation."""
        command = self._owner.resolve(access)
        target = TargetAdapter(self._store, command.evaluate_service)
        return BoundWorker(self._service, command, target)
