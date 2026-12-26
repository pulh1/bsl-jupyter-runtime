"""Own launch verification and the lifetime of one 1C client."""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Protocol
from uuid import uuid4

from onec_runtime.application.debugger import models as m
from onec_runtime.application.debugger.ports import DebuggerBootstrapPort, DebuggerControlPort, DebuggerPort


class OwnedProcess(Protocol):
    """An isolated client process owned by this launch."""

    def terminate_and_confirm(self) -> bool:
        """Request exit and confirm it through the process handle."""
        ...

    def has_exited(self) -> bool:
        """Observe the process handle without another termination request."""
        ...


@dataclass(frozen=True, slots=True)
class OpeningFailure:
    """A failed opening step with its debugger observations."""

    reason: m.Diagnostic
    observations: tuple[m.Observation, ...] = ()


def _confirmed[T](stop: m.Stop, outcome: m.Outcome[T]) -> T | OpeningFailure:
    if any(isinstance(event, m.Gap)
           or isinstance(event, m.Lost) and event.target == stop.target
           or isinstance(event, m.Stopped) and event.stop.target == stop.target
           for event in outcome.observations):
        return OpeningFailure(m.Diagnostic("launch_stop_lost"), outcome.observations)
    if not isinstance(outcome.result, m.Completed):
        return OpeningFailure(outcome.result.reason, outcome.observations)
    return outcome.result.value


def _check_value(debugger: DebuggerPort, stop: m.Stop, expression: str, expected: str,
                 *, type_name: str = "Строка") -> OpeningFailure | None:
    outcome = debugger.evaluate(stop.frames[0].address, expression)
    value = _confirmed(stop, outcome)
    if isinstance(value, OpeningFailure):
        return value
    if (not isinstance(value, m.Scalar) or value.value.type_name != type_name
            or value.value.presentation not in (expected, f'"{expected}"')):
        return OpeningFailure(m.Diagnostic("launch_unverified"), outcome.observations)
    return None


@dataclass(slots=True)
class _Launch(ABC):
    """Own one opening attempt until the absence of its targets is established."""

    _claimed: bool = field(default=False, init=False)
    _settled: m.Termination | None = field(default=None, init=False)

    def claim(self) -> None:
        """Reserve the launch before taking responsibility for cleanup."""
        if self._claimed:
            raise RuntimeError("Opening already attempted")
        self._claimed = True

    def terminate(self, control: DebuggerControlPort) -> m.Termination:
        """Keep confirmed absence final, even when another caller requests cleanup."""
        if self._settled is not None:
            return self._settled
        result = self._terminate(control)
        if result.presence is m.Presence.ABSENT:
            self._settled = result
        return result

    @abstractmethod
    def _terminate(self, control: DebuggerControlPort) -> m.Termination:
        """Establish exit through the authority for this launch."""


@dataclass(slots=True)
class FileLaunch(_Launch):
    """An isolated debugger and the process started by this application."""

    launch: Callable[[], OwnedProcess]
    process: OwnedProcess | None = field(default=None, init=False, repr=False)
    _exit_requested: bool = field(default=False, init=False)
    related_kind = "ServerEmulation"

    def prepare(self, port: DebuggerBootstrapPort, points: tuple[m.SourcePoint, ...]) -> m.Preparation:
        """Watch both targets of the isolated client from the beginning."""
        return port.prepare(points, m.Only("ManagedClient"), (self.related_kind,))

    def start(self) -> None:
        """Retain the launched process as the authority for termination."""
        self.process = self.launch()

    def verify(self, debugger: DebuggerPort, stop: m.Stop) -> OpeningFailure | None:
        """The isolated launch owns its client through the process handle."""
        if self.process is None:
            return OpeningFailure(m.Diagnostic("missing_process"))
        return None

    def _terminate(self, control: DebuggerControlPort) -> m.Termination:
        """Use only the process owner to establish exit."""
        if self.process is None:
            return m.Termination((), m.Presence.UNVERIFIED)
        if self._exit_requested:
            confirmed = self.process.has_exited()
        else:
            self._exit_requested = True
            confirmed = self.process.terminate_and_confirm()
        return m.Termination((), m.Presence.ABSENT if confirmed else m.Presence.UNVERIFIED)


@dataclass(slots=True)
class ServerLaunch(_Launch):
    """A launch on a shared debugger, authorized by its own verified token."""

    launch: Callable[[str], None]
    token: str = field(default="", init=False, repr=False)
    _client: m.TargetRef | None = field(default=None, init=False)
    _group_result: m.Termination | None = field(default=None, init=False)
    _client_result: m.Termination | None = field(default=None, init=False)
    related_kind = "Server"

    def prepare(self, port: DebuggerBootstrapPort, points: tuple[m.SourcePoint, ...]) -> m.Preparation:
        """Take the registry baseline before launching the client."""
        return port.prepare(points, m.New("ManagedClient"))

    def start(self) -> None:
        """Generate the required token and pass it to the launcher."""
        self.token = uuid4().hex
        self.launch(self.token)

    def verify(self, debugger: DebuggerPort, stop: m.Stop) -> OpeningFailure | None:
        """Grant control only after matching this launch on the same live stop."""
        if not self.token or not stop.frames:
            return OpeningFailure(m.Diagnostic("launch_unverified"))
        if failure := _check_value(debugger, stop, "ПараметрЗапуска", self.token):
            return failure
        self._client = stop.target
        return None

    def _terminate(self, control: DebuggerControlPort) -> m.Termination:
        """Terminate the related group first. Never repeat a possibly dispatched request."""
        if self._client is None:
            return m.Termination((), m.Presence.UNVERIFIED)
        group, client = m.Related(self._client, self.related_kind), m.Exact(self._client)
        if self._group_result is None:
            first = control.terminate(group)
            if first.requests or first.presence == m.Presence.ABSENT:
                self._group_result = first
        else:
            first = self._group_result
            if (first.presence == m.Presence.UNVERIFIED
                    and all(isinstance(reply, m.Completed) for _, reply in first.requests)):
                observed = control.observe_termination((group,))
                first = replace(first, presence=observed.presence,
                                observations=first.observations + observed.observations)
                self._group_result = first
        if (self._client_result is None and first.presence != m.Presence.UNVERIFIED
                and all(isinstance(reply, m.Completed) for _, reply in first.requests)):
            last = control.terminate(client)
            if last.requests or last.presence == m.Presence.ABSENT:
                self._client_result = last
        evidence = control.observe_termination((group, client))
        steps = (first, self._client_result, evidence)
        return m.Termination(
            tuple(request for step in steps if step for request in step.requests),
            evidence.presence,
            tuple(event for step in steps if step for event in step.observations),
        )


@dataclass(frozen=True, slots=True)
class ExtensionContract:
    """Positions and identities expected from the selected runtime extension."""

    managed: m.SourcePoint
    entry: m.SourcePoint
    service: m.SourcePoint
    product: str
    artifact: str
    protocol: str

    def verify(self, debugger: DebuggerPort, stop: m.Stop, *, managed: bool) -> OpeningFailure | None:
        """Check extension identity before enabling or continuing the service loop."""
        expected = self.managed if managed else self.entry
        if stop.error or not stop.frames or stop.frames[0].location != expected:
            return OpeningFailure(m.Diagnostic("unexpected_extension_stop"))
        for expression, value in (
            ("ИдентификаторПродуктаRuntime", self.product),
            ("ВерсияАртефактаRuntime", self.artifact),
            ("ВерсияПротоколаRuntime", self.protocol),
        ):
            if failure := _check_value(debugger, stop, expression, value):
                return failure
        if managed:
            guard = "ПродолжатьЦикл"
            if failure := _check_value(debugger, stop, guard, "Ложь", type_name="Булево"):
                return failure
            write = debugger.modify_value(stop.frames[0].address, m.ValuePath(guard), "Истина")
            result = _confirmed(stop, write)
            if isinstance(result, OpeningFailure):
                return result
            if not isinstance(result, m.Written):
                return OpeningFailure(m.Diagnostic("guard_write_failed"), write.observations)
            return _check_value(debugger, stop, guard, "Истина", type_name="Булево")
        return None


@dataclass(slots=True)
class Opening:
    """Evidence retained through handoff or cleanup of one launch attempt."""

    launch: FileLaunch | ServerLaunch
    extension: ExtensionContract
    preparation: m.Preparation | None = field(default=None, init=False)
    arrival: m.Arrival | None = field(default=None, init=False)
    transition: m.Transition | None = field(default=None, init=False)
    continuation: m.Continuation | None = field(default=None, init=False)

    termination: m.Termination | None = field(default=None, init=False)
    disconnection: m.Disconnection | None = field(default=None, init=False)

    def cleanup(self, control: DebuggerControlPort) -> None:
        """Settle owned work and release debugger resources after an unsuccessful handoff."""
        try:
            self.termination = self.launch.terminate(control)
        finally:
            self.disconnection = control.disconnect()

    @property
    def points(self) -> tuple[m.SourcePoint, ...]:
        """Return the same initial points for debugger setup and workspace handoff."""
        return tuple(dict.fromkeys((self.extension.managed, self.extension.entry, self.extension.service)))

    def run(self, bootstrap: DebuggerBootstrapPort, debugger: DebuggerPort) -> m.Stop | OpeningFailure:
        """Check both extension positions before returning the service stop."""
        self.preparation = self.launch.prepare(bootstrap, self.points)
        if self.preparation.blocked:
            return OpeningFailure(self.preparation.blocked, self.preparation.observations)
        if not isinstance(self.preparation.check, m.Completed):
            return OpeningFailure(m.Diagnostic("preparation_failed"), self.preparation.observations)
        self.launch.start()
        self.arrival = bootstrap.wait_for_stop()
        if not isinstance(self.arrival.stop, m.Completed):
            return OpeningFailure(self.arrival.stop.reason, self.arrival.observations)
        client = self.arrival.stop.value
        if failure := self.launch.verify(debugger, client):
            return failure
        if failure := self.extension.verify(debugger, client, managed=True):
            return failure
        self.transition = bootstrap.continue_to_related(client.target, self.launch.related_kind)
        entry = self.transition.continuation.stop
        if entry is None:
            return OpeningFailure(m.Diagnostic("related_stop_missing"), self.transition.continuation.observations)
        if failure := self.extension.verify(debugger, entry, managed=False):
            return failure
        self.continuation = debugger.continue_until_stop(entry.target)
        service = self.continuation.stop
        if (service is None or service.error or not service.frames
                or service.frames[0].location != self.extension.service):
            return OpeningFailure(m.Diagnostic("unexpected_service_stop"), self.continuation.observations)
        return service
