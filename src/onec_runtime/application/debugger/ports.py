"""Synchronous use-case interfaces to one live debugger."""
from typing import Protocol

from .models import (
    Arrival, Continuation, Disconnection, EvalOptions, Evaluation,
    FirstTarget, FrameAddress, Installed, Locals, Outcome,
    Preparation, Selection, SourcePoint, TargetRef, Termination, Transition, ValuePath, Write,
)


class DebuggerPort(Protocol):
    """Logical operations available to an admitted command."""

    def evaluate(self, frame: FrameAddress, expression: str,
                 options: EvalOptions = EvalOptions()) -> Outcome[Evaluation]:
        """Evaluate once and return the complete result or uncertainty."""
        ...

    def read_locals(self, frame: FrameAddress) -> Outcome[Locals]:
        """Read locals of this exact physical frame."""
        ...

    def modify_value(self, frame: FrameAddress, path: ValuePath,
                     expression: str) -> Outcome[Write]:
        """Assign one value without automatically retrying the expression."""
        ...

    def set_breakpoints(self, points: tuple[SourcePoint, ...]) -> Outcome[Installed]:
        """Replace the physical point set of the debugger interface."""
        ...

    def continue_until_stop(self, target: TargetRef) -> Continuation:
        """Resume once and await the next stop of the very same target."""
        ...


class DebuggerBootstrapPort(Protocol):
    """Access restricted to setup of the live session."""

    def prepare(self, initial_points: tuple[SourcePoint, ...], first: FirstTarget,
                also_watch: tuple[str, ...] = ()) -> Preparation:
        """Configure and verify the debugger before launching the client."""
        ...

    def wait_for_stop(self) -> Arrival:
        """Await the initial client stop without a Continue."""
        ...

    def continue_to_related(self, source: TargetRef, kind: str) -> Transition:
        """Continue a verified source to one related target during opening."""
        ...

    def finish_opening(self) -> None:
        """End the startup deadline at the verified service stop."""
        ...


class DebuggerControlPort(Protocol):
    """Service access restricted to the owner of the accepted execution."""

    def terminate(self, selection: Selection) -> Termination:
        """Request termination only for matches confirmed by a fresh registry."""
        ...

    def observe_termination(self, selections: tuple[Selection, ...]) -> Termination:
        """Check all selections at once without repeating a termination request."""
        ...

    def disconnect(self) -> Disconnection:
        """Release the debugger bindings and interface registration."""
        ...
