"""Resolve service access at the boundary of an already selected placement."""
from dataclasses import dataclass

from onec_runtime.application.debugger.models import FrameAddress
from onec_runtime.domain.execution.frames import AccessDenied, FrameBindings

from .access import CommandAccess
from .worker_points import PointWorkspace, WorkerPoints


@dataclass(frozen=True, slots=True)
class PublicationAccess:
    """All ports and the service address for this command only."""

    debugger: CommandAccess
    frame: FrameAddress
    points: WorkerPoints

    def require_valid(self) -> None:
        """Reject local work with a stale command view."""
        self.debugger.require_valid()


class Placement:
    """A service loop and the points workspace that belongs to it."""

    def __init__(self, frames: FrameBindings, workspace: PointWorkspace):
        self._frames = frames
        self._workspace = workspace

    def resolve(self, access: CommandAccess) -> PublicationAccess:
        """Require this loop's current command before selecting its service frame."""
        if access.state is not self._frames:
            raise AccessDenied("Foreign service loop")
        frame = access.service_frame()
        return PublicationAccess(access, frame, WorkerPoints(self._workspace, access))
