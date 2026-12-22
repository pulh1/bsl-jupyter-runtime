"""Advance a single publication using only observed effects of the supplied ports."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID, uuid4

from onec_runtime.domain.worker.catalog import CatalogError, WorkerCatalog
from onec_runtime.domain.worker.composition import WorkerComposition
from onec_runtime.domain.worker.generation import Confirmation, WorkerGeneration, WorkerSnapshot

from .artifacts import PublicationArtifacts
from .diagnostics import project_failure
from .ports import (
    CompilationFailure, Evidence, PointsPort, PointsRejected, PointsUnavailable,
    PreparedRoot, PublicationPort, TargetPlan,
)
from .reconciliation import matches_action


@dataclass(frozen=True, slots=True)
class PublicationResult:
    """Outcome of a request to update the Worker composition.

    ``unchanged`` and ``confirmed`` carry a usable snapshot. A rejected request
    may have a diagnostic but no attempt ID if it failed locally.
    ``unknown`` awaits reconciliation. With ``points_pending`` the root switch
    is confirmed and only the local breakpoint commit remains.
    """

    status: Literal["unchanged", "confirmed", "rejected", "unknown", "points_pending"]
    snapshot: WorkerSnapshot | None = None
    attempt_id: UUID | None = None
    diagnostic: object = field(default=None, repr=False)
    handle: object = field(default=None, repr=False)


@dataclass(slots=True, repr=False)
class _Publication:
    """State needed to resume one attempt at its first unsettled action."""

    target: PublicationPort
    points: PointsPort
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

    @property
    def index(self) -> int | None:
        """Return a batch index only while awaiting a registration batch."""
        return self.batch if self.action == "stage_batch" else None

    def send(self) -> Evidence:
        """Dispatch one staging, preparation, discard or breakpoint action."""
        match self.action:
            case "stage_batch":
                return self.target.stage_batch(self.plan, self.batch)
            case "prepare_root":
                return self.target.prepare_root(self.plan)
            case "discard_root":
                return self.target.discard_root(self.root)
            case "points" | "restore":
                try:
                    if self.action == "points":
                        self.points.install(self.point_plan)
                    else:
                        self.points.restore(self.point_plan)
                except PointsRejected:
                    outcome = "rejected"
                else:
                    outcome = "confirmed"
                return Evidence(self.action, self.plan.attempt_id, self.plan.target_id, outcome)
            case _:
                raise RuntimeError("unknown worker transition")


class Publisher:
    """Advance one candidate from local planning to a consistent catalog snapshot.

    A confirmed root switch is final. If the subsequent breakpoint commit
    fails, reconciliation resumes that local commit without repeating the switch.
    """

    def __init__(self, catalog: WorkerCatalog):
        """Use the session catalog as the sole owner of confirmed generations."""
        self._catalog = catalog
        self._pending: _Publication | None = None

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
            number = self._catalog.begin(attempt, snapshot.version, target.target_id)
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
            target, points, plan, composition, artifacts, policy, handle,
            "stage_batch" if plan.batch_count else "prepare_root",
        )
        return self._advance(self._pending)

    def reconcile(self, attempt_id: UUID, evidence: Evidence | None = None) -> PublicationResult:
        """Settle the pending action or resume local work and known cleanup obligations.

        Missing or unrelated evidence cannot settle an unknown remote action.
        """
        state = self._pending
        if state is None or state.plan.attempt_id != attempt_id:
            raise CatalogError("no such publication")
        if state.action == "commit_points" or state.retry_cleanup:
            state.retry_cleanup = False
            return self._advance(state)
        if evidence is None:
            return PublicationResult("unknown", attempt_id=attempt_id)
        return self._advance(state, evidence)

    def _advance(self, state: _Publication, reply: Evidence | None = None) -> PublicationResult:
        attempt = state.plan.attempt_id
        late = reply is not None
        while True:
            if state.action == "commit_points":
                try:
                    state.points.commit(state.point_plan)
                except Exception:
                    return PublicationResult("points_pending", attempt_id=attempt)
                view = self._catalog.finish(attempt, handle=state.handle)
                self._pending = None
                return PublicationResult("confirmed", view, attempt, handle=state.handle)

            if reply is None:
                try:
                    if state.action == "swap_root":
                        reply = state.target.swap_root(
                            state.root, self._catalog.retains_previous(attempt),
                        )
                    else:
                        reply = state.send()
                except Exception:
                    # A port exception alone is never proof of a remote rejection.
                    return PublicationResult("unknown", attempt_id=attempt)
            if not matches_action(reply, state.plan, state.action, state.index, state.root):
                return PublicationResult("unknown", attempt_id=attempt)
            if late and state.action in ("points", "restore"):
                state.points.observe(state.point_plan, state.action, reply.outcome)
            late = False
            if reply.outcome == "rejected":
                if state.action in ("discard_root", "restore"):
                    # Only a proven lack of effect permits a new cleanup request.
                    state.retry_cleanup = True
                    return PublicationResult("unknown", attempt_id=attempt, diagnostic="cleanup_due")
                state.diagnostic = reply.facts or state.action + "_rejected"
                if isinstance(reply.facts, CompilationFailure):
                    state.diagnostic = project_failure(state.artifacts, reply.facts)
                if state.action == "swap_root":
                    state.action = "restore"
                elif state.action == "points":
                    state.action = "discard_root"
                else:
                    return self._reject(state)
            elif state.action == "stage_batch":
                state.batch += 1
                if state.batch == state.plan.batch_count:
                    state.action = "prepare_root"
            elif state.action == "prepare_root":
                state.root = reply.facts
                self._prepare_points(state)
            elif state.action == "points":
                state.action = "swap_root"
            elif state.action == "swap_root":
                self._catalog.confirm(attempt, Confirmation(
                    state.composition, state.artifacts.layout, state.plan.root_key,
                    state.plan.manifest_id, state.root.registrations,
                ))
                state.action = "commit_points"
            elif state.action == "restore":
                state.action = "discard_root"
            elif state.action == "discard_root":
                return self._reject(state)
            reply = None

    def _prepare_points(self, state: _Publication) -> None:
        plan = state.plan
        candidate = WorkerGeneration(
            plan.generation, state.composition, state.artifacts.layout, plan.root_key,
            plan.manifest_id, plan.target_id, state.root.registrations,
        )
        view = WorkerSnapshot(0, candidate, state.composition.methods)
        views = (view, *self._catalog.retained(plan.attempt_id))
        try:
            state.point_plan = state.points.prepare(views, state.policy)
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
        return PublicationResult("rejected", attempt_id=state.plan.attempt_id,
                                 diagnostic=state.diagnostic)
