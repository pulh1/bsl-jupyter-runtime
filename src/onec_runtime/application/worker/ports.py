"""Application-facing evidence. No transport or session objects cross this boundary."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol
from uuid import UUID

from onec_runtime.domain.worker.generation import Registration, WorkerGeneration, WorkerSnapshot

if TYPE_CHECKING:
    from onec_runtime.domain.worker.composition import WorkerComposition
    from .artifacts import PublicationArtifacts


@dataclass(frozen=True, slots=True, repr=False)
class TargetPlan:
    attempt_id: UUID
    target_id: UUID
    generation: int
    previous_root: str
    root_key: str
    manifest_id: str
    batch_count: int


@dataclass(frozen=True, slots=True, repr=False)
class PreparedRoot:
    plan: TargetPlan
    registrations: tuple[Registration, ...]


@dataclass(frozen=True, slots=True, repr=False)
class CompilationFailure:
    module: str
    registration_name: str
    line: int | None = None
    column: int | None = None


@dataclass(frozen=True, slots=True, repr=False)
class Evidence:
    action: str
    attempt_id: UUID
    target_id: UUID
    outcome: Literal["confirmed", "rejected", "unknown"]
    facts: object = None
    index: int | None = None

    def matches(self, plan: TargetPlan, action: str, index: int | None) -> bool:
        return (self.attempt_id, self.target_id, self.action, self.index) == (
            plan.attempt_id, plan.target_id, action, index,
        )


class PublicationPort(Protocol):
    target_id: UUID

    def plan(self, attempt_id: UUID, generation: int, previous_root: str,
             composition: WorkerComposition, artifacts: PublicationArtifacts) -> TargetPlan: ...
    def stage_batch(self, plan: TargetPlan, index: int) -> Evidence: ...
    def prepare_root(self, plan: TargetPlan) -> Evidence: ...
    def swap_root(self, prepared: PreparedRoot, retain_previous: bool) -> Evidence: ...
    def discard_root(self, prepared: PreparedRoot) -> Evidence: ...
    def release_root(self, root: WorkerGeneration, operation_id: UUID) -> Evidence: ...


class PointsRejected(Exception):
    """A proven incompatibility or rejection without an uncertain installation."""


class PointsUnavailable(PointsRejected):
    """An earlier installation has no confirmed outcome."""


class PointsPort(Protocol):
    def require_available(self) -> None: ...
    def prepare(self, views: tuple[WorkerSnapshot, ...], policy: str) -> object: ...
    def install(self, plan: object) -> None: ...
    def commit(self, plan: object) -> None: ...
    def restore(self, plan: object) -> None: ...
    def observe(self, plan: object, action: str, outcome: str) -> None: ...
