"""Coordinate logical Worker point bindings with the confirmed debugger workspace."""
from dataclasses import dataclass
from uuid import UUID

from onec_runtime.application.debugger.models import (
    Completed, ModuleAddress, NotSent, Rejected, SourcePoint,
)
from onec_runtime.application.debugger.ports import DebuggerPort
from onec_runtime.application.worker.ports import PointsNotSent, PointsRejected, PointsUnavailable
from onec_runtime.bsl.source.artifacts import SourceRef
from onec_runtime.domain.worker.generation import WorkerSnapshot

from .worker_projection import Projection

_OBJECT_ID = UUID("2a00a4fa-8ea9-4dc4-9de1-472044c40101")
_PROPERTY_ID = UUID("a637f77f-3840-441d-a1c3-699c8c5cb7e0")


@dataclass(frozen=True, slots=True)
class WorkerPoint:
    """One logical source breakpoint, independent of its physical installation."""

    id: UUID
    module: str
    source: SourceRef
    line: int
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class ResolvedPoint:
    """All physical positions still required for a logical definition."""

    definition: WorkerPoint
    locations: tuple[SourcePoint, ...]


@dataclass(frozen=True, slots=True)
class PointPlan:
    """Local changes and the full physical sets on either side of publication."""

    version: int
    before: tuple[SourcePoint, ...]
    after: tuple[SourcePoint, ...]
    resolutions: tuple[ResolvedPoint, ...]


class InstallationUnknown(RuntimeError):
    """The remote set may have changed. Never treat this as a refusal."""


class PointWorkspace:
    """Confirmed physical set, logical definitions and unconfirmed replacement, if any."""

    def __init__(self, service_points: tuple[SourcePoint, ...]):
        self.service_points = service_points
        self.installed = service_points
        self.pending: tuple[SourcePoint, ...] | None = None
        self.definitions: tuple[WorkerPoint, ...] = ()
        self.resolutions: tuple[ResolvedPoint, ...] = ()
        self.version = 0
        self.committed: PointPlan | None = None

    def define(self, definitions: tuple[WorkerPoint, ...]) -> None:
        """Stage the desired definitions for the next binding plan."""
        self.definitions = definitions
        self.version += 1


class WorkerPoints:
    """Provide the Worker points port using only this command's debugger."""

    def __init__(self, workspace: PointWorkspace, debugger: DebuggerPort):
        self._workspace = workspace
        self._debugger = debugger

    def require_available(self) -> None:
        """A lost installation reply blocks every dependent installation."""
        if self._workspace.pending is not None:
            raise PointsUnavailable("Previous installation is unconfirmed")

    def prepare(self, views: tuple[WorkerSnapshot, ...], policy: str) -> PointPlan:
        """Resolve the proposed revision first, then include all retained positions."""
        self.require_available()
        ws = self._workspace
        physical = dict.fromkeys(ws.service_points)
        resolutions = []
        projections = {}
        for definition in ws.definitions:
            name = definition.module.casefold()
            locations = []
            for i, view in enumerate(views):
                key = (view, name)
                if key not in projections:
                    projections[key] = Projection(view, name)
                match = projections[key].resolve(definition.source, definition.line)
                if match.reason is not None:
                    if i == 0 and policy != "release":
                        if policy == "reset_incompatible":
                            break
                        if definition.enabled:
                            raise PointsRejected("Incompatible source revision")
                    continue
                registration = next(
                    item for item in view.generation.registrations if item.name.casefold() == name
                )
                module = ModuleAddress("ExtMDModule", registration.temp_storage_url,
                                       _OBJECT_ID, _PROPERTY_ID)
                locations.append(SourcePoint(module, match.generated_line))
            else:
                unique = tuple(dict.fromkeys(locations))
                resolutions.append(ResolvedPoint(definition, unique))
                if definition.enabled:
                    physical.update(dict.fromkeys(unique))
        return PointPlan(ws.version, ws.installed, tuple(physical), tuple(resolutions))

    def _replace(self, desired: tuple[SourcePoint, ...]) -> None:
        self.require_available()
        ws = self._workspace
        if set(ws.installed) == set(desired):
            return
        outcome = self._debugger.set_breakpoints(desired)
        if isinstance(outcome.result, NotSent):
            raise PointsNotSent("Installation was not dispatched")
        if isinstance(outcome.result, Rejected):
            raise PointsRejected("Installation rejected")
        if not isinstance(outcome.result, Completed):
            ws.pending = desired
            raise InstallationUnknown("Installation outcome is unknown")
        ws.installed = desired

    def install(self, plan: PointPlan) -> None:
        """Preserve unrelated points and avoid resending an identical set."""
        if self._workspace.version != plan.version:
            raise PointsRejected("Stale breakpoint definitions")
        self._replace(plan.after)

    def restore(self, plan: PointPlan) -> None:
        """Restore the previous set only for a confirmed inactive candidate."""
        self._replace(plan.before)

    def commit(self, plan: PointPlan) -> None:
        """Publish the logical bindings after remote effects are confirmed."""
        self.require_available()
        ws = self._workspace
        if ws.committed is plan:
            return
        if ws.version != plan.version or set(ws.installed) != set(plan.after):
            raise PointsRejected("Workspace changed after installation")
        ws.resolutions = plan.resolutions
        ws.define(tuple(item.definition for item in plan.resolutions))
        ws.committed = plan
