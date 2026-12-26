"""Apply debugger observations at command scope, including nested operations."""
from __future__ import annotations

from collections.abc import Callable
from typing import Protocol
from uuid import UUID

from onec_runtime.application.debugger import models as m
from onec_runtime.application.debugger.ports import DebuggerControlPort, DebuggerPort
from onec_runtime.domain.execution.frames import AccessDenied, FrameBindings, FrameRef, StopRef


class SessionBusy(RuntimeError):
    """An exclusive command already owns this live session."""


class OwnedProcess(Protocol):
    """The launch owner's authority over one disposable File client."""

    def terminate_and_confirm(self) -> bool:
        """Request exit once and report whether the owned process actually exited."""
        ...


def apply_observations(state: FrameBindings, events: tuple[m.Observation, ...]) -> None:
    """Apply loss before the consumer can request another dependent action."""
    for event in events:
        if isinstance(event, m.Gap):
            state.invalidate()
        elif isinstance(event, m.Lost):
            state.invalidate(event.target)
        elif isinstance(event, m.Stopped):
            state.invalidate(event.stop.target)


class CommandAccess:
    """A single execution's view of the debugger and its confirmed stop."""

    def __init__(self, state: FrameBindings, debugger: DebuggerPort,
                 active: Callable[[], bool], *, expected: StopRef | None = None):
        stop = state.current
        if stop is None or expected is not None and stop != expected:
            raise AccessDenied("Requested stop is unavailable")
        self.state = state
        self.stop = stop
        self._debugger = debugger
        self._active = active
        self._closed = False
        self.unresolved = False
        self.remote_work_possible = False
        self.observations: list[m.Observation] = []

    def revoke(self) -> None:
        """End this command's right to use the port."""
        self._closed = True

    def terminate_interrupted_work(self, control: DebuggerControlPort,
                                   process: OwnedProcess | None) -> m.Termination:
        """Resolve an accepted Stop after a possibly unfinished call returns."""
        target = self.state.target
        self.state.invalidate()
        if process is not None:
            confirmed = process.terminate_and_confirm()
            return m.Termination((), m.Presence.ABSENT if confirmed else m.Presence.UNVERIFIED)
        return control.terminate_bound_session(target)

    def _available(self) -> bool:
        return (not self._closed and not self.unresolved
                and self._active() and self.stop == self.state.current)

    def require_valid(self) -> None:
        """Authorize local use of context-bound data as well as remote operations."""
        if not self._available():
            raise AccessDenied("Execution access expired")

    def resolve(self, frame: FrameRef) -> m.FrameAddress:
        """Resolve a user-selected frame without changing writeback bindings."""
        self.require_valid()
        return m.FrameAddress(*self.state.resolve(frame))

    def service_frame(self) -> m.FrameAddress:
        """Select the frame containing the live execution context."""
        self.require_valid()
        return m.FrameAddress(*self.state.selected(self.stop))

    def origin_frame(self) -> m.FrameAddress:
        """Select the original user frame for writeback."""
        self.require_valid()
        return m.FrameAddress(*self.state.selected(self.stop, origin=True))

    def _observe(self, events: tuple[m.Observation, ...]) -> None:
        apply_observations(self.state, events)
        self.observations.extend(events)

    def _call(self, operation, *args, frame: m.FrameAddress | None = None,
              executes_code: bool = False):
        try:
            if frame is None:
                self.require_valid()
            elif self.resolve(FrameRef(self.stop, frame.level)) != frame:
                raise AccessDenied("Different target")
        except AccessDenied:
            return m.Outcome(m.NotSent(m.Diagnostic("access_denied")))
        outcome = operation(*args)
        self._observe(outcome.observations)
        self.unresolved = isinstance(outcome.result, m.Unknown)
        self.remote_work_possible = self.unresolved and executes_code
        return outcome

    def evaluate(self, frame: m.FrameAddress, expression: str,
                 options: m.EvalOptions = m.EvalOptions()) -> m.Outcome[m.Evaluation]:
        """Evaluate under the current command's binding."""
        return self._call(self._debugger.evaluate, frame, expression, options,
                          frame=frame, executes_code=True)

    def read_locals(self, frame: m.FrameAddress) -> m.Outcome[m.Locals]:
        """Read the selected frame while the stop is current."""
        return self._call(self._debugger.read_locals, frame, frame=frame)

    def modify_value(self, frame: m.FrameAddress, path: m.ValuePath, expression: str) -> m.Outcome[m.Write]:
        """Record any uncertainty before the next write or Continue."""
        return self._call(self._debugger.modify_value, frame, path, expression,
                          frame=frame, executes_code=True)

    def set_breakpoints(self, points: tuple[m.SourcePoint, ...]) -> m.Outcome[m.Installed]:
        """Use the same access for workspace changes as for evaluation."""
        return self._call(self._debugger.set_breakpoints, points)

    def continue_until_stop(self, target: UUID, expected: m.ExpectedTarget) -> m.Continuation:
        """Fence the old stop and preserve all known continuation evidence."""
        if not self._available() or self.state.target != target:
            return m.Continuation(m.NotSent(m.Diagnostic("access_denied")), None, end=m.End.NOT_SENT)
        previous = self.state.suspend(self.stop)
        outcome = self._debugger.continue_until_stop(target, expected)
        self._observe(outcome.observations)
        if isinstance(outcome.step, (m.NotSent, m.Rejected)):
            self.state.restore_unmoved(previous)
        elif outcome.end != m.End.STOPPED:
            self.unresolved = True
            self.remote_work_possible = outcome.end != m.End.TARGET_ENDED
            self.state.invalidate(target)
        return outcome
