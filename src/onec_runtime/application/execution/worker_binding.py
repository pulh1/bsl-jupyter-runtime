"""Resolve service access at the boundary of an already selected placement."""
from dataclasses import dataclass

from onec_runtime.application.debugger.models import EvalOptions, Evaluation, Result
from onec_runtime.domain.execution.frames import AccessDenied, FrameBindings

from .access import CommandAccess
from .worker_points import BreakpointWorkspace, WorkerPoints


@dataclass(frozen=True, slots=True)
class PublicationAccess:
    """Expose only service evaluation and Worker point coordination."""

    _access: CommandAccess
    points: WorkerPoints

    def require_valid(self) -> None:
        """Reject local work with a stale command view."""
        self._access.require_valid()

    def evaluate_service(self, expression: str, options: EvalOptions) -> Result[Evaluation]:
        """Deliver the result after execution has applied the observations."""
        return self._access.evaluate_service(expression, options).result


class Placement:
    """A service loop and the points workspace that belongs to it."""

    def __init__(self, frames: FrameBindings, workspace: BreakpointWorkspace):
        self._frames = frames
        self._workspace = workspace

    def resolve(self, access: CommandAccess) -> PublicationAccess:
        """Require this loop's current command before handing off to Worker."""
        if access.stop.session != self._frames.session:
            raise AccessDenied("Foreign service loop")
        access.require_valid()
        return PublicationAccess(access, WorkerPoints(self._workspace, access._install_points))
