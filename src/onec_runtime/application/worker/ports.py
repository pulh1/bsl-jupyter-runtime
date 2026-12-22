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
    """Identity of a proposed root, its expected predecessor and the batches to stage.

    A zero batch count means the target already has every required registration.
    """

    attempt_id: UUID
    target_id: UUID
    generation: int
    previous_root: str
    root_key: str
    manifest_id: str
    batch_count: int


@dataclass(frozen=True, slots=True, repr=False)
class PreparedRoot:
    """A fully wired candidate and its confirmed registrations, ready for a switch."""

    plan: TargetPlan
    registrations: tuple[Registration, ...]


@dataclass(frozen=True, slots=True, repr=False)
class CompilationFailure:
    """A target compilation error tied to a registration in the rejected candidate.

    Line and column refer to the generated module when the target supplies them.
    """

    module: str
    registration_name: str
    line: int | None = None
    column: int | None = None


@dataclass(frozen=True, slots=True, repr=False)
class Evidence:
    """Observed outcome of one action on a specific target.

    The ID belongs to the publication or release. Batch actions also carry
    an index. An unknown outcome leaves the action pending for reconciliation.
    """

    action: str
    attempt_id: UUID
    target_id: UUID
    outcome: Literal["confirmed", "rejected", "unknown"]
    facts: object = None
    index: int | None = None

    def matches(self, plan: TargetPlan, action: str, index: int | None) -> bool:
        """Check the attempt, target, action and batch identity independently of outcome."""
        return (self.attempt_id, self.target_id, self.action, self.index) == (
            plan.attempt_id, plan.target_id, action, index,
        )


class PublicationPort(Protocol):
    """Perform individual publication and cleanup actions on one target.

    Report rejection only when the outcome is known. A missing reply leaves
    the effect unknown and cannot authorize another invocation.
    """

    target_id: UUID

    def plan(self, attempt_id: UUID, generation: int, previous_root: str,
             composition: WorkerComposition, artifacts: PublicationArtifacts) -> TargetPlan:
        """Plan the root and missing registrations locally before the first dispatch."""
        ...

    def stage_batch(self, plan: TargetPlan, index: int) -> Evidence:
        """Register one planned batch and account for any confirmed partial success."""
        ...

    def prepare_root(self, plan: TargetPlan) -> Evidence:
        """Create and wire the candidate instances while the current root stays active."""
        ...

    def swap_root(self, prepared: PreparedRoot, retain_previous: bool) -> Evidence:
        """Activate the prepared root and preserve its predecessor when requested."""
        ...

    def discard_root(self, prepared: PreparedRoot) -> Evidence:
        """Remove an abandoned candidate that never became active."""
        ...

    def release_root(self, root: WorkerGeneration, operation_id: UUID) -> Evidence:
        """Drop an inactive retained root while keeping its registrations reusable."""
        ...


class PointsRejected(Exception):
    """A proven conflict or refusal that left the requested installation unapplied."""


class PointsUnavailable(PointsRejected):
    """An earlier installation has no confirmed outcome."""


class PointsPort(Protocol):
    """Coordinate breakpoint bindings for the selected and retained source views."""

    def require_available(self) -> None:
        """Raise PointsUnavailable before dispatch if an earlier installation is unresolved."""
        ...

    def prepare(self, views: tuple[WorkerSnapshot, ...], policy: str) -> object:
        """Plan bindings for the proposed current view followed by all retained views."""
        ...

    def install(self, plan: object) -> None:
        """Apply the proposed locations while preserving unrelated workspace entries."""
        ...

    def commit(self, plan: object) -> None:
        """Record the confirmed bindings and any removals in the local definitions."""
        ...

    def restore(self, plan: object) -> None:
        """Reinstate the previous locations after a proven refusal to switch roots."""
        ...

    def observe(self, plan: object, action: str, outcome: str) -> None:
        """Settle a pending install or restore from a late reply without resending it."""
        ...
