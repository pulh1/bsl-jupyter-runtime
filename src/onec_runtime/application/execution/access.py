"""Apply debugger observations at command scope, including nested operations."""
from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from onec_runtime.application.debugger import models as m
from onec_runtime.application.debugger.ports import DebuggerControlPort, DebuggerPort
from onec_runtime.bsl.language.lexer import is_identifier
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


def terminate_interrupted_work(state: FrameBindings, control: DebuggerControlPort,
                               process: OwnedProcess | None) -> m.Termination:
    """Let the admission owner settle an interruption after the command returns."""
    target = state.target
    state.invalidate()
    if process is not None:
        confirmed = process.terminate_and_confirm()
        return m.Termination((), m.Presence.ABSENT if confirmed else m.Presence.UNVERIFIED)
    return control.terminate_bound_session(target)


def _inspection_expression(path: m.ValuePath) -> str | None:
    """Render only a BSL variable, named fields and nonnegative integer indices."""
    if not isinstance(path.root, str) or not is_identifier(path.root):
        return None
    parts = [path.root]
    for key in path.elements:
        if type(key) is int and key >= 0:
            parts.append(f"[{key}]")
        elif isinstance(key, str) and is_identifier(key, after_dot=True):
            parts.append("." + key)
        else:
            return None
    return "".join(parts)


class CommandAccess:
    """Actions bound to one admitted execution and its original stop."""

    def __init__(self, state: FrameBindings, debugger: DebuggerPort,
                 active: Callable[[], bool], *, expected: StopRef | None = None,
                 observations: tuple[m.Observation, ...] = ()):
        stop = state.current
        if stop is None or expected is not None and stop != expected:
            raise AccessDenied("Requested stop is unavailable")
        self._state = state
        self._stop = stop
        self._debugger = debugger
        self._active = active
        self._unresolved = False
        self._remote_work_possible = False
        self._observations = list(observations)

    @property
    def stop(self) -> StopRef:
        """Return the immutable reference captured at admission."""
        return self._stop

    @property
    def observations(self) -> tuple[m.Observation, ...]:
        """Report observations already applied to the session."""
        return tuple(self._observations)

    @property
    def unresolved(self) -> bool:
        """Indicate whether ordinary admission must remain blocked."""
        return self._unresolved

    @property
    def remote_work_possible(self) -> bool:
        """Indicate whether interruption may require target termination."""
        return self._remote_work_possible

    def _available(self) -> bool:
        return not self._unresolved and self._active() and self.stop == self._state.current

    def require_valid(self) -> None:
        """Authorize local use of context-bound data as well as remote operations."""
        if not self._available():
            raise AccessDenied("Execution access expired")

    def _observe(self, events: tuple[m.Observation, ...]) -> None:
        apply_observations(self._state, events)
        self._observations.extend(events)

    def _call(self, operation, *args, address: Callable[[], m.FrameAddress] | None = None,
              executes_code: bool = False):
        try:
            self.require_valid()
            if address is not None:
                args = (address(), *args)
        except AccessDenied:
            return m.Outcome(m.NotSent(m.Diagnostic("access_denied")))
        outcome = operation(*args)
        self._observe(outcome.observations)
        self._unresolved = isinstance(outcome.result, m.Unknown)
        self._remote_work_possible = self._unresolved and executes_code
        return outcome

    def _view(self, ref: FrameRef) -> m.FrameAddress:
        return m.FrameAddress(*self._state.resolve(ref))

    def _selected(self, *, origin: bool = False) -> m.FrameAddress:
        return m.FrameAddress(*self._state.selected(self.stop, origin=origin))

    def read_locals(self, frame: FrameRef) -> m.Outcome[m.Locals]:
        """Read only the frame selected for inspection on this stop."""
        return self._call(self._debugger.read_locals, address=lambda: self._view(frame))

    def read_value(self, frame: FrameRef, path: m.ValuePath,
                   options: m.EvalOptions = m.EvalOptions()) -> m.Outcome[m.Evaluation]:
        """Inspect a structured value path without accepting a free-form expression."""
        expression = _inspection_expression(path)
        if expression is None:
            return m.Outcome(m.NotSent(m.Diagnostic("invalid_path")))
        return self._call(self._debugger.evaluate, expression, options,
                          address=lambda: self._view(frame), executes_code=True)

    def evaluate_service(self, expression: str,
                         options: m.EvalOptions = m.EvalOptions()) -> m.Outcome[m.Evaluation]:
        """Evaluate on the confirmed service frame of this stop."""
        return self._call(self._debugger.evaluate, expression, options, address=self._selected,
                          executes_code=True)

    def write_capture_root(self, root: str, expression: str) -> m.Outcome[m.Write]:
        """Write one captured variable on its origin, independent of inspection."""
        if not isinstance(root, str) or not is_identifier(root):
            return m.Outcome(m.NotSent(m.Diagnostic("invalid_root")))
        return self._call(self._debugger.modify_value, m.ValuePath(root), expression,
                          address=lambda: self._selected(origin=True), executes_code=True)

    def _install_points(self, points: tuple[m.SourcePoint, ...]) -> m.Outcome[m.Installed]:
        """Install the complete set supplied by this execution's workspace."""
        return self._call(self._debugger.set_breakpoints, points)

    def continue_until_stop(self) -> m.Continuation:
        """Resume this stop's target once and fence the previous frame."""
        if not self._available():
            return m.Continuation(m.NotSent(m.Diagnostic("access_denied")), None, end=m.End.NOT_SENT)
        target = self._state.target
        previous = self._state.suspend(self.stop)
        outcome = self._debugger.continue_until_stop(target, m.Exact(target))
        self._observe(outcome.observations)
        if isinstance(outcome.step, (m.NotSent, m.Rejected)):
            self._state.restore_unmoved(previous)
        elif outcome.end != m.End.STOPPED:
            self._unresolved = True
            self._remote_work_possible = outcome.end != m.End.TARGET_ENDED
            self._state.invalidate(target)
        return outcome
