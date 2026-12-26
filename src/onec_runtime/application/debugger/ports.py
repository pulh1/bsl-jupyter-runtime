"""Synchronous use-case interfaces to one live debugger."""
from typing import Protocol

from .models import (
    Arrival, Binding, Continuation, Disconnection, EvalOptions, Evaluation,
    ExpectedTarget, FrameAddress, Installed, LaunchClient, Locals, Outcome,
    Preparation, SourcePoint, TargetRef, Termination, ValuePath, Write,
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

    def continue_until_stop(self, target: TargetRef, expected: ExpectedTarget) -> Continuation:
        """Resume once and distinguish acknowledgement from the next stop."""
        ...


class DebuggerBootstrapPort(Protocol):
    """Access restricted to setup of the live session."""

    def prepare(self, initial_points: tuple[SourcePoint, ...]) -> Preparation:
        """Configure and verify the debugger before launching the client."""
        ...

    def wait_for_stop(self, expected: LaunchClient) -> Arrival:
        """Await the initial client stop without a Continue."""
        ...

    def bind_client(self, client: TargetRef) -> Binding:
        """Bind the launch client that the application has verified."""
        ...

    def finish_opening(self) -> None:
        """End the startup deadline at the verified service stop."""
        ...


class DebuggerControlPort(Protocol):
    """Service access restricted to the owner of the accepted execution."""

    def terminate_bound_session(self, target: TargetRef) -> Termination:
        """Request termination of the bound server session."""
        ...

    def observe_termination(self, target: TargetRef) -> Termination:
        """Check absence without issuing another termination request."""
        ...

    def disconnect(self) -> Disconnection:
        """Release the debugger bindings and interface registration."""
        ...
