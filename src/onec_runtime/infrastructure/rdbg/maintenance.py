"""Coordinate optional idle service with exclusive access to a debugger."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from math import isfinite
from threading import Condition, Event, Thread
from uuid import UUID

from onec_runtime.application.debugger import models as m
from onec_runtime.application.debugger.ports import DebuggerControlPort
from onec_runtime.application.execution.access import (
    AccessDenied, CommandAccess, SessionBusy, apply_observations,
)
from onec_runtime.domain.execution.frames import FrameBindings, StopRef

from .session import RdbgSession


class Maintenance:
    """Infrastructure handoff between a timer, an admitted command and shutdown."""

    def __init__(self, session: RdbgSession, *, interval_s: float,
                 terminate: Callable[[DebuggerControlPort], m.Termination] | None = None):
        if not isfinite(interval_s) or interval_s <= 0:
            raise ValueError("The idle interval must be positive and finite")
        self._session = session
        self._terminate = terminate
        self.termination: m.Termination | None = None
        self._interval = interval_s
        self._guard = Condition()
        self._execution: UUID | None = None
        self._stop = False
        self._tick = self._closing = self._blocked = self._control = False
        self._idle: list[m.Observation] = []
        self._shutdown = Event()
        self._thread: Thread | None = None
        session.bind_admission(self._admit)

    def _admit(self) -> bool:
        # The same lock linearizes transport entry and acceptance of Stop.
        with self._guard:
            return self._control or (not self._closing and not self._stop and not self._blocked)

    def start(self) -> None:
        """Schedule idle work only for debuggers requiring periodic service."""
        with self._guard:
            if self._closing or self._thread is not None:
                return
            self._thread = Thread(target=self._run, daemon=True, name="RDBG idle service")
            self._thread.start()

    def _run(self) -> None:
        while not self._shutdown.wait(self._interval):
            self.try_maintain()

    def try_maintain(self) -> bool:
        """Skip busy ticks without enqueuing work or entering the application."""
        with self._guard:
            if (self._execution is not None or self._tick or self._control
                    or self._closing or self._blocked):
                return False
            self._tick = True
        events: tuple[m.Observation, ...] | None = (m.Gap(),)
        try:
            events = self._session.maintain(self._interval)
            return events is not None
        finally:
            with self._guard:
                self._idle.extend(events or ())
                self._tick = False
                self._guard.notify_all()

    def request_stop(self, execution_id: UUID) -> bool:
        """Signal one execution without waiting for the network or consuming events."""
        with self._guard:
            if execution_id != self._execution or self._control:
                return False
            self._stop = True
            return True

    @contextmanager
    def command(self, execution_id: UUID, state: FrameBindings,
                *, expected: StopRef | None = None) -> Iterator[CommandAccess]:
        """Exclude ticks until the command returns and revoke all borrowed access."""
        with self._guard:
            if self._execution is not None or self._control:
                raise SessionBusy("Debugger in use")
            if self._closing or self._blocked:
                raise AccessDenied("Ordinary access closed")
            self._execution = execution_id
            self._stop = False
        access = None
        live = True
        try:
            with self._guard:
                self._guard.wait_for(lambda: not self._tick)
                pending, self._idle = tuple(self._idle), []
            apply_observations(state, pending)
            if not self._admit():
                raise AccessDenied("Command interrupted before handoff")
            access = CommandAccess(state, self._session, lambda: live and self._admit(),
                                   expected=expected, observations=pending)
            yield access
        finally:
            live = False
            with self._guard:
                terminate = self._stop and access is not None and access.remote_work_possible
                if access is not None and access.unresolved:
                    self._blocked = True
                self._control = terminate
                self._execution = None
                self._stop = False
                self._guard.notify_all()
            if terminate:
                try:
                    state.invalidate()
                    self.termination = self._terminate_owned()
                finally:
                    with self._guard:
                        self._control = False
                        self._guard.notify_all()

    def _terminate_owned(self) -> m.Termination:
        if self._terminate is None:
            return m.Termination((), m.Presence.UNVERIFIED)
        return self._terminate(self._session)

    def terminate(self) -> m.Termination:
        """Allow final termination or observation under exclusive control."""
        with self.control():
            self.termination = self._terminate_owned()
            return self.termination

    @contextmanager
    def control(self) -> Iterator[RdbgSession]:
        """Retain single ownership during termination, verification and disconnect."""
        with self._guard:
            if self._execution is not None or self._control:
                raise SessionBusy("Debugger in use")
            self._control = True
            self._closing = True
            self._shutdown.set()
            self._guard.wait_for(lambda: not self._tick)
        try:
            yield self._session
        finally:
            with self._guard:
                self._control = False
                self._guard.notify_all()

    def close(self) -> m.Disconnection:
        """Prevent new work, stop the timer and disconnect under exclusive access."""
        with self._guard:
            self._closing = True
            self._shutdown.set()
            self._guard.wait_for(lambda: self._execution is None and not self._control)
        if self._thread:
            self._thread.join()
        with self.control() as debugger:
            return debugger.disconnect()
