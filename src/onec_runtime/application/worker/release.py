"""Release source views and inactive roots without touching physical registrations."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID, uuid4

from onec_runtime.domain.worker.catalog import CatalogError, WorkerCatalog
from onec_runtime.domain.worker.generation import Pin, ReleasePlan

from .ports import Evidence, PointsPort, PointsRejected, PublicationPort


@dataclass(frozen=True, slots=True)
class ReleaseResult:
    """Outcome and stable operation ID for release of a single hold.

    A rejected cleanup can be resumed by ID. An unknown outcome requires
    evidence before the pending remote action can be settled.
    """

    status: Literal["confirmed", "rejected", "unknown"]
    operation_id: UUID


@dataclass(slots=True, repr=False)
class _Cleanup:
    """Outstanding release plan and the next action to perform or reconcile."""

    id: UUID
    plan: ReleasePlan
    target: PublicationPort
    points: PointsPort
    action: str = "prepare"
    point_plan: object = None
    awaiting: bool = False


class Releaser:
    """Coordinate breakpoint cleanup and removal of unreferenced inactive roots."""

    def __init__(self, catalog: WorkerCatalog):
        """Use the same catalog that issued the pins and API handles."""
        self._catalog = catalog
        self._pending: _Cleanup | None = None

    def release(self, pin: Pin, *, target: PublicationPort, points: PointsPort) -> ReleaseResult:
        """Release one pin and preserve every root still used by another view."""
        self._check_target(target)
        return self._start(self._catalog.plan_release(pin), target, points)

    def release_handle(self, handle: object, *, target: PublicationPort,
                       points: PointsPort) -> ReleaseResult:
        """Release the current module API hold on its original target."""
        self._check_target(target)
        return self._start(self._catalog.plan_release_handle(handle), target, points)

    def _check_target(self, target: PublicationPort) -> None:
        active = self._catalog.snapshot().generation
        if not active or active.target_id != target.target_id:
            raise CatalogError("release requires the same target")

    def _start(self, plan: ReleasePlan, target: PublicationPort, points: PointsPort) -> ReleaseResult:
        operation = uuid4()
        if plan.pin.snapshot in plan.remaining:
            self._catalog.commit_release(plan)
            return ReleaseResult("confirmed", operation)
        self._pending = _Cleanup(operation, plan, target, points)
        return self._advance(self._pending)

    def reconcile(self, operation_id: UUID, reply: Evidence | None = None) -> ReleaseResult:
        """Resume cleanup by its original ID, waiting for evidence of uncertain effects."""
        state = self._pending
        if not state or operation_id != state.id:
            raise CatalogError("unknown release")
        if state.awaiting:
            if reply is None:
                return ReleaseResult("unknown", state.id)
            return self._observe(state, reply)
        return self._advance(state)

    def _observe(self, state: _Cleanup, reply: Evidence) -> ReleaseResult:
        if (reply.attempt_id != state.id or reply.target_id != state.target.target_id
                or reply.action != state.action or reply.index is not None
                or reply.outcome not in ("confirmed", "rejected")):
            return ReleaseResult("unknown", state.id)
        if state.action == "points":
            state.points.observe(state.point_plan, state.action, reply.outcome)
        if reply.outcome == "rejected":
            state.awaiting = False
            return ReleaseResult("rejected", state.id)
        if state.action == "release_root":
            if reply.facts != state.plan.remove_root.root_key:
                return ReleaseResult("unknown", state.id)
            state.action = "finish"
        else:
            state.action = "commit"
        state.awaiting = False
        return self._advance(state)

    def _advance(self, state: _Cleanup) -> ReleaseResult:
        try:
            if state.action == "prepare":
                state.point_plan = state.points.prepare(state.plan.remaining, "release")
                state.action = "points"
            if state.action == "points":
                state.awaiting = True
                state.points.install(state.point_plan)
                state.awaiting = False
                state.action = "commit"
            if state.action == "commit":
                state.points.commit(state.point_plan)
                state.action = "release_root" if state.plan.remove_root else "finish"
            if state.action == "release_root":
                state.awaiting = True
                reply = state.target.release_root(state.plan.remove_root, state.id)
                return self._observe(state, reply)
        except PointsRejected:
            state.awaiting = False
            state.action = "prepare"
            return ReleaseResult("rejected", state.id)
        except Exception:
            return ReleaseResult("unknown" if state.awaiting else "rejected", state.id)
        self._catalog.commit_release(state.plan)
        self._pending = None
        return ReleaseResult("confirmed", state.id)
