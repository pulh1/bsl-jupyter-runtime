"""Release source views and inactive roots without touching physical registrations."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID, uuid4

from onec_runtime.domain.worker.catalog import CatalogError, WorkerCatalog
from onec_runtime.domain.worker.generation import Pin, ReleasePlan

from .ports import PointsNotSent, PointsPort, PointsRejected, PublicationPort


@dataclass(frozen=True, slots=True)
class ReleaseResult:
    """Outcome and stable operation ID for release of a single hold.

    A rejected or unsent cleanup can be resumed by ID. An unknown outcome
    preserves the hold and prevents another dispatch.
    """

    status: Literal["not_sent", "confirmed", "rejected", "unknown"]
    operation_id: UUID


@dataclass(slots=True, repr=False)
class _Cleanup:
    """Outstanding release plan and the next action to perform or reconcile."""

    id: UUID
    plan: ReleasePlan
    action: str = "prepare"
    point_plan: object = None
    uncertain: bool = False


class Releaser:
    """Coordinate breakpoint cleanup and removal of unreferenced inactive roots."""

    def __init__(self, catalog: WorkerCatalog):
        """Use the same catalog that issued the pins and API handles."""
        self._catalog = catalog
        self._pending: _Cleanup | None = None

    def release(self, pin: Pin, *, target: PublicationPort, points: PointsPort) -> ReleaseResult:
        """Release one pin and preserve every root still used by another view."""
        return self._start(self._catalog.plan_release(pin), target, points)

    def release_handle(self, handle: object, *, target: PublicationPort,
                       points: PointsPort) -> ReleaseResult:
        """Release the current module API hold on its original target."""
        return self._start(self._catalog.plan_release_handle(handle), target, points)

    def _start(self, plan: ReleasePlan, target: PublicationPort, points: PointsPort) -> ReleaseResult:
        operation = uuid4()
        if plan.pin.snapshot in plan.remaining:
            self._catalog.commit_release(plan)
            return ReleaseResult("confirmed", operation)
        self._pending = _Cleanup(operation, plan)
        return self._advance(self._pending, target, points)

    def reconcile(self, operation_id: UUID, *, target: PublicationPort,
                  points: PointsPort) -> ReleaseResult:
        """Resume only known outstanding work using the current command."""
        state = self._pending
        if not state or operation_id != state.id:
            raise CatalogError("unknown release")
        if state.uncertain:
            return ReleaseResult("unknown", state.id)
        return self._advance(state, target, points)

    def _advance(self, state: _Cleanup, target: PublicationPort, points: PointsPort) -> ReleaseResult:
        try:
            if state.action == "prepare":
                state.point_plan = points.prepare(state.plan.remaining, "release")
                state.action = "points"
            if state.action == "points":
                state.uncertain = True
                try:
                    points.install(state.point_plan)
                except PointsRejected as error:
                    state.uncertain = False
                    state.action = "prepare"
                    return ReleaseResult(
                        "not_sent" if isinstance(error, PointsNotSent) else "rejected", state.id,
                    )
                state.uncertain = False
                state.action = "commit"
            if state.action == "commit":
                points.commit(state.point_plan)
                state.action = "release_root" if state.plan.remove_root else "finish"
            if state.action == "release_root":
                state.uncertain = True
                root = state.plan.remove_root
                reply = target.release_root(root, state.id)
                if (reply.attempt_id != state.id or reply.action != state.action
                        or reply.index is not None):
                    return ReleaseResult("unknown", state.id)
                if reply.outcome in ("rejected", "not_sent"):
                    state.uncertain = False
                    return ReleaseResult(reply.outcome, state.id)
                if reply.outcome != "confirmed" or reply.facts != root.root_key:
                    return ReleaseResult("unknown", state.id)
                state.action = "finish"
                state.uncertain = False
        except Exception:
            return ReleaseResult("unknown" if state.uncertain else "rejected", state.id)
        self._catalog.commit_release(state.plan)
        self._pending = None
        return ReleaseResult("confirmed", state.id)
