"""Plan Worker breakpoints over the candidate and all retained source views."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol
from uuid import UUID, uuid4

from onec_runtime.application.worker.ports import PointsRejected, PointsUnavailable
from onec_runtime.breakpoint_workspace import (
    BreakpointWorkspaceController,
    BreakpointWorkspaceOutcomeUnknown,
    ModuleLocation,
    StaleWorkspace,
    WorkspaceSnapshot,
)
from onec_runtime.application.execution.worker_projection import (
    LineMapping, Projection as _Projection, SourceLine, map_generated_line, resolve_source_line,
)
from onec_runtime.bsl.source.artifacts import SourceRef

if TYPE_CHECKING:
    from onec_runtime.application.worker.ports import WorkerSnapshot
    from onec_runtime.breakpoint_workspace import BreakpointSession


_OBJECT_ID = UUID("2a00a4fa-8ea9-4dc4-9de1-472044c40101")
_PROPERTY_ID = UUID("a637f77f-3840-441d-a1c3-699c8c5cb7e0")


class Definition(Protocol):
    id: UUID
    canonical_module: str
    source_unit: SourceRef
    line: int


class DefinitionOwner(Protocol):
    def point_definitions(self) -> tuple[int, tuple[tuple[Definition, bool], ...]]: ...
    def commit_points(self, plan: PointPlan) -> None: ...


@dataclass(frozen=True, slots=True)
class Removal:
    breakpoint_id: UUID
    reason: str


@dataclass(frozen=True, slots=True, repr=False)
class Resolution:
    breakpoint_id: UUID
    locations: frozenset[ModuleLocation]
    reason: str | None


@dataclass(frozen=True, slots=True)
class ReloadReport:
    generation: int
    policy: str
    removals: tuple[Removal, ...]

    @property
    def committed_removals(self) -> tuple[UUID, ...]:
        return tuple(item.breakpoint_id for item in self.removals)


@dataclass(frozen=True, slots=True, repr=False)
class PointPlan:
    proposal_id: UUID
    expected_catalog_version: int
    previous: WorkspaceSnapshot
    desired: WorkspaceSnapshot
    resolutions: tuple[Resolution, ...]
    report: ReloadReport | None


@dataclass(frozen=True, slots=True, repr=False)
class _Pending:
    plan: PointPlan
    action: str
    proposal: WorkspaceSnapshot


class WorkerPoints:
    def __init__(
        self, definitions: DefinitionOwner, workspace: BreakpointWorkspaceController,
        *, port: BreakpointSession | None = None,
    ):
        self._definitions = definitions
        self._workspace = workspace
        self._port = port
        self._pending: _Pending | None = None
        self.last_reload_report: ReloadReport | None = None

    def require_available(self) -> None:
        try:
            self._workspace.require_confirmed()
        except BreakpointWorkspaceOutcomeUnknown as error:
            raise PointsUnavailable() from error

    def prepare(self, views: tuple[WorkerSnapshot, ...], policy: str) -> PointPlan:
        if policy not in ("strict", "reset_incompatible", "release"):
            raise PointsRejected("Invalid Worker reload policy")
        self.require_available()
        previous = self._workspace.confirmed_snapshot
        version, definitions = self._definitions.point_definitions()
        projections = {}
        resolutions, removals, desired_slots = [], [], []
        for definition, enabled in definitions:
            name = definition.canonical_module
            locations = set()
            reason = None
            for index, view in enumerate(views):
                key = (view, name)
                if key not in projections:
                    projections[key] = _Projection(view, name)
                result = projections[key].resolve(definition.source_unit, definition.line)
                if result.reason is not None:
                    reason = result.reason
                    if index == 0 and policy != "release":
                        if policy == "reset_incompatible":
                            removals.append(Removal(definition.id, reason))
                            break
                        if enabled:
                            raise PointsRejected("Worker breakpoint incompatible with candidate")
                    continue
                registration = next(
                    r for r in view.generation.registrations if r.name.casefold() == name
                )
                locations.add(ModuleLocation(
                    "ExtMDModule", registration.temp_storage_url, _OBJECT_ID,
                    _PROPERTY_ID, result.generated_line,
                ))
            else:
                if enabled:
                    desired_slots.extend(locations)
                resolutions.append(Resolution(
                    definition.id, frozenset(locations), None if locations else reason,
                ))
        report = (
            None if policy == "release"
            else ReloadReport(views[0].generation.number, policy, tuple(removals))
        )
        desired = self._workspace.prepare_worker(previous, tuple(desired_slots))
        return PointPlan(uuid4(), version, previous, desired, tuple(resolutions), report)

    def _install(self, plan: PointPlan, action: str, desired: WorkspaceSnapshot) -> None:
        try:
            self._workspace.install(desired, port=self._port)
        except StaleWorkspace as error:
            raise PointsRejected("Stale Worker breakpoint workspace") from error
        except BreakpointWorkspaceOutcomeUnknown:
            self._pending = _Pending(plan, action, desired)
            raise

    def install(self, plan: PointPlan) -> None:
        version, _ = self._definitions.point_definitions()
        if version != plan.expected_catalog_version:
            raise PointsRejected("Stale Worker breakpoint definitions")
        self._install(plan, "points", plan.desired)

    def restore(self, plan: PointPlan) -> None:
        previous = self._workspace.prepare_worker(plan.desired, plan.previous.worker_slots)
        self._install(plan, "restore", previous)

    def commit(self, plan: PointPlan) -> None:
        self._workspace.require_confirmed()
        if self._workspace.confirmed_snapshot is not plan.desired:
            raise PointsRejected("Worker workspace is not current")
        self._definitions.commit_points(plan)
        if plan.report is not None:
            self.last_reload_report = plan.report

    def observe(self, plan: PointPlan, action: str, outcome: str) -> None:
        """Apply the verified outcome of the pending installation without resending it."""
        pending = self._pending
        if pending is None or pending.plan is not plan or pending.action != action:
            raise ValueError("No matching Worker breakpoint installation")
        self._workspace.reconcile(pending.proposal, installed=outcome == "confirmed")
        self._pending = None
