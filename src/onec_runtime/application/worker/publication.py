"""Advance a single publication using only observed effects of the supplied ports."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID, uuid4

from onec_runtime.domain.worker.catalog import CatalogError, WorkerCatalog
from onec_runtime.domain.worker.composition import WorkerComposition
from onec_runtime.domain.worker.generation import PreparedGeneration, WorkerSnapshot
from onec_runtime.domain.worker.methods import MethodDelta

from .artifacts import PublicationArtifacts
from .diagnostics import project_failure
from .ports import (
    CompilationFailure, Evidence, PointsNotSent, PointsPort, PointsRejected, PointsUnavailable,
    PreparedRoot, PublicationPort, TargetPlan,
)
from .reconciliation import matches_action


@dataclass(frozen=True, slots=True)
class PublicationResult:
    """Outcome of a request to update the Worker composition.

    ``unchanged`` and ``confirmed`` carry a usable snapshot. A rejected request
    may have a diagnostic but no attempt ID if it failed locally.
    An unknown remote effect blocks the placement. With ``points_pending``
    only the local breakpoint commit remains.
    """

    status: Literal["not_sent", "unchanged", "confirmed", "rejected", "unknown", "points_pending"]
    snapshot: WorkerSnapshot | None = None
    attempt_id: UUID | None = None
    diagnostic: object = field(default=None, repr=False)
    handle: object = field(default=None, repr=False)


@dataclass(slots=True, repr=False)
class _Publication:
    """State needed to resume one attempt at its first unsettled action."""

    plan: TargetPlan
    composition: WorkerComposition
    artifacts: PublicationArtifacts
    policy: str
    handle: object | None
    action: str
    batch: int = 0
    root: PreparedRoot | None = None
    point_plan: object = None
    diagnostic: object = None
    retry_cleanup: bool = False
    not_sent: bool = False

    @property
    def index(self) -> int | None:
        """Return a batch index only while awaiting a registration batch."""
        return self.batch if self.action == "stage_batch" else None

    def send(self, target: PublicationPort, points: PointsPort) -> Evidence:
        """Dispatch one staging, preparation, discard or breakpoint action."""
        match self.action:
            case "stage_batch":
                return target.stage_batch(self.plan, self.batch)
            case "prepare_root":
                return target.prepare_root(self.plan)
            case "discard_root":
                return target.discard_root(self.root)
            case "points" | "restore":
                try:
                    if self.action == "points":
                        points.install(self.point_plan)
                    else:
                        points.restore(self.point_plan)
                except PointsNotSent:
                    outcome = "not_sent"
                except PointsRejected:
                    outcome = "rejected"
                else:
                    outcome = "confirmed"
                return Evidence(self.action, self.plan.attempt_id, outcome)
            case _:
                raise RuntimeError("unknown worker transition")


@dataclass(slots=True, repr=False)
class _MapChange:
    attempt_id: UUID
    point_plan: object
    installed: bool = False


class Publisher:
    """Advance one candidate from local planning to a consistent catalog snapshot.

    A confirmed root switch is final. If the subsequent breakpoint commit
    fails, reconciliation resumes that local commit without repeating the switch.
    """

    def __init__(self, catalog: WorkerCatalog):
        """Use the session catalog as the sole owner of confirmed generations."""
        self._catalog = catalog
        self._pending: _Publication | _MapChange | None = None

    def publish(
        self, snapshot: WorkerSnapshot, composition: WorkerComposition,
        artifacts: PublicationArtifacts, *, target: PublicationPort,
        points: PointsPort, policy: str,
        make_handle: Callable[[int, str], object] | None = None,
    ) -> PublicationResult:
        """Start publication from the exact snapshot used to prepare the candidate.

        Reject stale or busy state before dispatch. Only a fully confirmed
        publication can expose the optional handle to the caller.
        """
        attempt = uuid4()
        try:
            if snapshot is not self._catalog.snapshot():
                raise CatalogError("stale preparation")
            points.require_available()
            number = self._catalog.begin(attempt, snapshot.version)
        except PointsUnavailable:
            return PublicationResult("rejected", diagnostic="points_unavailable")
        except CatalogError:
            return PublicationResult("rejected", diagnostic="stale_or_busy")
        previous = snapshot.generation.root_key if snapshot.generation else ""
        try:
            plan = target.plan(attempt, number, previous, composition, artifacts)
            handle = make_handle(number, plan.manifest_id) if make_handle else None
        except Exception:
            # Planning is local. No request has been dispatched yet.
            self._catalog.reject(attempt)
            return PublicationResult("rejected", attempt_id=attempt, diagnostic="planning_failed")
        self._pending = _Publication(
            plan, composition, artifacts, policy, handle,
            "stage_batch" if plan.batch_count else "prepare_root",
        )
        return self._advance(self._pending, target, points)

    def rebind(self, snapshot: WorkerSnapshot, delta: MethodDelta, *,
               points: PointsPort) -> PublicationResult:
        """Plan a map-only transition against the proposed and independently held views."""
        attempt = uuid4()
        proposed = self._catalog.begin_rebind(attempt, snapshot.version, delta)
        if proposed is snapshot:
            return PublicationResult("unchanged", snapshot)
        try:
            points.require_available()
            plan = points.prepare((proposed, *self._catalog.retained(attempt)), "strict")
        except Exception as error:
            self._catalog.reject(attempt)
            reason = "points_unavailable" if isinstance(error, PointsUnavailable) else "points_incompatible"
            return PublicationResult("rejected", diagnostic=reason)

        change = _MapChange(attempt, plan)
        self._pending = change
        try:
            points.install(plan)
        except PointsRejected as error:
            self._catalog.reject(attempt)
            self._pending = None
            status = "not_sent" if isinstance(error, PointsNotSent) else "rejected"
            return PublicationResult(status, diagnostic="points_rejected")
        except Exception:
            return PublicationResult("unknown", attempt_id=attempt)
        change.installed = True
        return self._finish_map(change, points)

    def _finish_map(self, change: _MapChange, points: PointsPort) -> PublicationResult:
        if not change.installed:
            return PublicationResult("unknown", attempt_id=change.attempt_id)
        try:
            points.commit(change.point_plan)
        except Exception:
            return PublicationResult("points_pending", attempt_id=change.attempt_id)
        view = self._catalog.rebind(change.attempt_id)
        self._pending = None
        return PublicationResult("unchanged", view)

    def reconcile(self, attempt_id: UUID, *, target: PublicationPort,
                  points: PointsPort) -> PublicationResult:
        """Resume local work or known cleanup. An uncertain effect is final."""
        state = self._pending
        if isinstance(state, _MapChange) and state.attempt_id == attempt_id:
            return self._finish_map(state, points)
        if not isinstance(state, _Publication) or state.plan.attempt_id != attempt_id:
            raise CatalogError("no such publication")
        if state.action == "commit_points" or state.retry_cleanup:
            state.retry_cleanup = False
            return self._advance(state, target, points)
        return PublicationResult("unknown", attempt_id=attempt_id)

    def _advance(self, state: _Publication, target: PublicationPort,
                 points: PointsPort) -> PublicationResult:
        attempt = state.plan.attempt_id
        while True:
            if state.action == "commit_points":
                try:
                    points.commit(state.point_plan)
                except Exception:
                    return PublicationResult("points_pending", attempt_id=attempt)
                view = self._catalog.finish(attempt, handle=state.handle)
                self._pending = None
                return PublicationResult("confirmed", view, attempt, handle=state.handle)

            try:
                if state.action == "swap_root":
                    reply = target.swap_root(state.root, self._catalog.retains_previous(attempt))
                else:
                    reply = state.send(target, points)
            except Exception:
                reply = Evidence(state.action, attempt, "unknown")
            if not matches_action(reply, state.plan, state.action, state.index, state.root):
                if state.action == "swap_root":
                    self._catalog.uncertain_swap(attempt)
                return PublicationResult("unknown", attempt_id=attempt)
            if reply.outcome in ("rejected", "not_sent"):
                if state.action in ("discard_root", "restore"):
                    state.retry_cleanup = True
                    return PublicationResult("unknown", attempt_id=attempt, diagnostic="cleanup_due")
                state.not_sent = reply.outcome == "not_sent"
                state.diagnostic = reply.facts or f"{state.action}_{reply.outcome}"
                if isinstance(reply.facts, CompilationFailure):
                    state.diagnostic = project_failure(state.artifacts, reply.facts)
                if state.action == "swap_root":
                    state.action = "restore"
                elif state.action == "points":
                    state.action = "discard_root"
                else:
                    return self._reject(state)
                if state.not_sent:
                    state.retry_cleanup = True
                    return PublicationResult("unknown", attempt_id=attempt, diagnostic="cleanup_due")
            elif state.action == "stage_batch":
                state.batch += 1
                if state.batch == state.plan.batch_count:
                    state.action = "prepare_root"
            elif state.action == "prepare_root":
                state.root = reply.facts
                self._prepare_points(state, points)
            elif state.action == "points":
                state.action = "swap_root"
            elif state.action == "swap_root":
                self._catalog.confirm(attempt)
                state.action = "commit_points"
            elif state.action == "restore":
                state.action = "discard_root"
            elif state.action == "discard_root":
                return self._reject(state)

    def _prepare_points(self, state: _Publication, points: PointsPort) -> None:
        plan = state.plan
        view = self._catalog.propose(plan.attempt_id, PreparedGeneration(
            state.composition, state.artifacts.layout, plan.root_key,
            plan.manifest_id, state.root.registrations,
        ))
        views = (view, *self._catalog.retained(plan.attempt_id))
        try:
            state.point_plan = points.prepare(views, state.policy)
        except PointsUnavailable:
            state.diagnostic = "points_unavailable"
            state.action = "discard_root"
        except Exception:
            # Point planning is local; the new root still needs to be discarded.
            state.diagnostic = "points_incompatible"
            state.action = "discard_root"
        else:
            state.action = "points"

    def _reject(self, state: _Publication) -> PublicationResult:
        self._catalog.reject(state.plan.attempt_id)
        self._pending = None
        return PublicationResult("not_sent" if state.not_sent else "rejected",
                                 attempt_id=state.plan.attempt_id, diagnostic=state.diagnostic)
