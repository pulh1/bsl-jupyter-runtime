"""Resources granted together for the lifetime of one command."""
from dataclasses import dataclass

from onec_runtime.application.worker.service import BoundWorker

from .access import CommandAccess
from .worker_points import BreakpointChanges


@dataclass(frozen=True, slots=True)
class CommandContext:
    """Use the selected stop, Worker placement and breakpoint workspace together."""

    access: CommandAccess
    worker: BoundWorker
    points: BreakpointChanges
