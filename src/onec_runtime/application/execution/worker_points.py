"""Keep service, user, capture and Worker breakpoints in one debugger workspace."""
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import UUID

from onec_runtime.application.debugger.models import (
    Completed, Installed, ModuleAddress, NotSent, Outcome, Rejected, SourcePoint,
)
from onec_runtime.application.worker.ports import PointsNotSent, PointsRejected, PointsUnavailable
from onec_runtime.application.worker.projection import Projection
from onec_runtime.bsl.source.artifacts import SourceRef
from onec_runtime.domain.worker.generation import WorkerSnapshot

from .access import CommandAccess

type Install = Callable[[tuple[SourcePoint, ...]], Outcome[Installed]]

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


class BreakpointWorkspace:
    """Confirmed physical set, logical definitions and unconfirmed replacement, if any."""

    def __init__(self, service_points: tuple[SourcePoint, ...]):
        self.service_points = service_points
        self.user_points: tuple[SourcePoint, ...] = ()
        self.capture_points: tuple[SourcePoint, ...] = ()
        self.installed = service_points
        self.staged: PointPlan | None = None
        self.pending: tuple[SourcePoint, ...] | None = None
        self._proposal: tuple[WorkerPoint, ...] | None = None
        self.resolutions: tuple[ResolvedPoint, ...] = ()
        self.version = 0
        self.committed: PointPlan | None = None

    def require_available(self) -> None:
        """Block unrelated changes until a staged or uncertain installation settles."""
        if self.pending is not None or self.staged is not None:
            raise PointsUnavailable("Previous breakpoint change is unsettled")

    @property
    def definitions(self) -> tuple[WorkerPoint, ...]:
        """Return only definitions committed with their physical bindings."""
        return tuple(item.definition for item in self.resolutions)

    def define(self, definitions: tuple[WorkerPoint, ...]) -> None:
        """Propose definitions for this command's next publication or map change."""
        self.require_available()
        self._proposal = definitions
        self.version += 1

    @contextmanager
    def changes(self, access: CommandAccess) -> Iterator["BreakpointChanges"]:
        """Discard unused definitions if the command never reaches planning."""
        try:
            yield BreakpointChanges(self, access)
        finally:
            self._proposal = None

    def publication_definitions(self) -> tuple[WorkerPoint, ...]:
        """Consume a proposal once, including an explicit removal of all points."""
        proposal, self._proposal = self._proposal, None
        return self.definitions if proposal is None else proposal

    def physical(self, user: tuple[SourcePoint, ...], capture: tuple[SourcePoint, ...],
                 resolutions: tuple[ResolvedPoint, ...]) -> tuple[SourcePoint, ...]:
        """Combine all owners, preserving one copy of each full physical address."""
        locations = dict.fromkeys((*self.service_points, *user, *capture))
        for item in resolutions:
            if item.definition.enabled:
                locations.update(dict.fromkeys(item.locations))
        return tuple(locations)

    def _replace(self, desired: tuple[SourcePoint, ...], install: Install) -> None:
        if self.pending is not None:
            raise PointsUnavailable("Previous installation is unconfirmed")
        if set(self.installed) == set(desired):
            return
        outcome = install(desired)
        if isinstance(outcome.result, NotSent):
            raise PointsNotSent("Installation was not dispatched")
        if isinstance(outcome.result, Rejected):
            raise PointsRejected("Installation rejected")
        if not isinstance(outcome.result, Completed):
            self.pending = desired
            raise InstallationUnknown("Installation outcome is unknown")
        self.installed = desired


class BreakpointChanges:
    """Change one logical group under the current command's admission."""

    def __init__(self, workspace: BreakpointWorkspace, access: CommandAccess):
        self._workspace = workspace
        self._access = access

    def replace_user(self, points: tuple[SourcePoint, ...]) -> None:
        """Replace user locations while retaining other groups and shared addresses."""
        self._change(points, self._workspace.capture_points)

    def replace_capture(self, points: tuple[SourcePoint, ...]) -> None:
        """Replace only capture locations, preserving user and Worker locations."""
        self._change(self._workspace.user_points, points)

    def _change(self, user: tuple[SourcePoint, ...], capture: tuple[SourcePoint, ...]) -> None:
        self._access.require_valid()
        ws = self._workspace
        ws.require_available()
        ws._replace(ws.physical(user, capture, ws.resolutions), self._access._install_points)
        ws.user_points, ws.capture_points = user, capture
        ws.version += 1

    def define_worker(self, definitions: tuple[WorkerPoint, ...]) -> None:
        """Propose definitions for this command's next Worker publication or map change."""
        self._access.require_valid()
        self._workspace.define(definitions)


class WorkerPoints:
    """Coordinate publication with the same workspace as all other groups."""

    def __init__(self, workspace: BreakpointWorkspace, install: Install):
        self._workspace = workspace
        self._install = install

    def require_available(self) -> None:
        """Block planning while a prior change remains unsettled."""
        self._workspace.require_available()

    def prepare(self, views: tuple[WorkerSnapshot, ...], policy: str) -> PointPlan:
        """Resolve the proposed revision first, then include all retained positions."""
        self.require_available()
        ws = self._workspace
        resolutions = []
        projections = {}
        definitions = ws.definitions if policy == "release" else ws.publication_definitions()
        for definition in definitions:
            name = definition.module.casefold()
            locations = []
            for i, view in enumerate(views):
                key = (view, name)
                if key not in projections:
                    projections[key] = Projection(view, name)
                match = projections[key].resolve(definition.source, definition.line)
                if match.generated_line is None:
                    if i == 0 and policy != "release":
                        if policy == "reset_incompatible":
                            break
                        if definition.enabled:
                            raise PointsRejected("Incompatible source revision")
                    continue
                registration = projections[key].registration
                if registration is None:
                    raise PointsRejected("Missing Worker registration")
                module = ModuleAddress("ExtMDModule", registration.temp_storage_url,
                                       _OBJECT_ID, _PROPERTY_ID)
                locations.append(SourcePoint(module, match.generated_line))
            else:
                unique = tuple(dict.fromkeys(locations))
                resolutions.append(ResolvedPoint(definition, unique))
        resolved = tuple(resolutions)
        after = ws.physical(ws.user_points, ws.capture_points, resolved)
        return PointPlan(ws.version, ws.installed, after, resolved)

    def install(self, plan: PointPlan) -> None:
        """Preserve unrelated points and avoid resending an identical set."""
        if self._workspace.version != plan.version:
            raise PointsRejected("Stale breakpoint definitions")
        self.require_available()
        self._workspace._replace(plan.after, self._install)
        self._workspace.staged = plan

    def restore(self, plan: PointPlan) -> None:
        """Restore the previous set only for a confirmed inactive candidate."""
        self._workspace._replace(plan.before, self._install)
        self._workspace.staged = None

    def commit(self, plan: PointPlan) -> None:
        """Publish the logical bindings after remote effects are confirmed."""
        ws = self._workspace
        if ws.committed is plan:
            return
        if ws.staged is not plan:
            raise PointsRejected("Workspace changed after installation")
        ws.resolutions = plan.resolutions
        ws.version += 1
        ws.staged = None
        ws.committed = plan
