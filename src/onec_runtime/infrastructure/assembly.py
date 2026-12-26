"""Composition root for a verified debugger and one command-scoped Worker placement."""
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

from onec_runtime.application.debugger.models import Disconnection, SourcePoint, Stop, Termination
from onec_runtime.application.execution.opening import FileLaunch, Opening, OpeningFailure, ServerLaunch
from onec_runtime.application.execution.context import CommandContext
from onec_runtime.application.execution.worker_binding import Placement
from onec_runtime.application.execution.worker_points import BreakpointWorkspace
from onec_runtime.application.worker.inputs import RevisionSource
from onec_runtime.bsl.module_catalog import SessionCommonModuleCatalog
from onec_runtime.domain.execution.frames import FrameBindings, StopRef

from .rdbg.client import RdbgClient
from .rdbg.maintenance import Maintenance
from .rdbg.session import RdbgSession
from .rdbg.transport import RdbgTransport
from .worker.binding import WorkerBinding
from .worker.epf import EpfPacker
from .worker.metadata import ProjectMetadata
from .worker.notebook import notebook_header


@contextmanager
def connection(host: str, port: int, alias: str, *,
               timeout_s: float, opening_timeout_s: float,
               instance_id: UUID | None = None, recovery_timeout_s: float = 30) -> Iterator[RdbgSession]:
    """Create one UI and HTTP transport for bootstrap through final disconnect.

    The caller retains control for verifying target termination and any partial
    cleanup before leaving the transport context.
    """
    ui = uuid4()
    transport = RdbgTransport(host, port, ui)
    try:
        client = RdbgClient(transport, alias, ui, timeout_s=timeout_s)
        yield RdbgSession(client, instance_id=instance_id,
                          opening_timeout_s=opening_timeout_s, recovery_timeout_s=recovery_timeout_s)
    finally:
        transport.close()


class LiveBinding:
    """Compose services once when bootstrap hands over its verified service stop."""

    def __init__(self, debugger: RdbgSession, stop: Stop, service_points: tuple[SourcePoint, ...],
                 *, service_level: int, interval_s: float, project: Path | None = None,
                 launch: FileLaunch | ServerLaunch | None = None):
        self.frames = FrameBindings()
        levels = tuple(frame.address.level for frame in stop.frames)
        self.frames.open_service(stop.target, levels, service_level)
        self.workspace = BreakpointWorkspace(service_points)
        revisions = RevisionSource()
        metadata = None
        if project is not None:
            metadata = ProjectMetadata(SessionCommonModuleCatalog(project, profile="server"), revisions)
        self._worker = WorkerBinding(
            Placement(self.frames, self.workspace), uuid4(), metadata=metadata, revisions=revisions,
            packer=EpfPacker(), header=notebook_header(),
        )
        self._owner = Maintenance(debugger, interval_s=interval_s,
                                  terminate=launch.terminate if launch else None)
        debugger.finish_opening()
        self._owner.start()

    @classmethod
    def open(cls, debugger: RdbgSession, opening: Opening, *, interval_s: float,
             project: Path | None = None) -> "LiveBinding | OpeningFailure":
        """Use the same launch for opening, interruption and shutdown."""
        opening.launch.claim()
        binding = None
        try:
            stop = opening.run(debugger, debugger)
            if isinstance(stop, OpeningFailure):
                return stop
            binding = cls(debugger, stop, opening.points, service_level=stop.frames[0].address.level,
                          interval_s=interval_s, project=project, launch=opening.launch)
            return binding
        finally:
            if binding is None:
                opening.cleanup(debugger)

    def terminate(self) -> Termination:
        """Stop admission and settle the launch separately from disconnecting."""
        return self._owner.terminate()

    @contextmanager
    def command(self, execution_id: UUID, *, expected: StopRef | None = None
                ) -> Iterator[CommandContext]:
        """Grant stop actions, breakpoint changes and Worker access for one call."""
        with self._owner.command(execution_id, self.frames, expected=expected) as access:
            with self.workspace.changes(access) as points:
                yield CommandContext(access, self._worker.for_command(access), points)

    def request_stop(self, execution_id: UUID) -> bool:
        """Signal only the current execution."""
        return self._owner.request_stop(execution_id)

    def close(self) -> Disconnection:
        """End idle service and release this binding's debugger resources."""
        return self._owner.close()
