"""Correlate one logical debugger operation at a time in a single live UI."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from math import isfinite
from time import monotonic
from uuid import UUID, uuid4

from onec_runtime.application.debugger import models as m
from onec_runtime.rdbg.models import DebugTarget, StopEvent, TargetId

from . import conversion, messages as wire, xml_codec
from .client import RdbgClient
from .lifecycle import Lifecycle


class RdbgSession(Lifecycle):
    """Single reader and owner of protocol progress, including late replies."""

    def __init__(self, client: RdbgClient, *, alias: str | None = None,
                 server: bool = False, opening_timeout_s: float | None = None,
                 instance_id: UUID | None = None, clock: Callable[[], float] = monotonic,
                 recovery_timeout_s: float = 30.0,
                 stopped: Callable[[], bool] = lambda: False):
        if not isfinite(recovery_timeout_s) or recovery_timeout_s <= 0:
            raise ValueError("recovery timeout must be positive and finite")
        self._client = client
        self._clock = clock
        self._last_ping = -float("inf")
        self._bound = False
        self._stopped = stopped
        self._recovery = recovery_timeout_s
        self._targets: dict[UUID, DebugTarget] = {}
        self._ended: set[UUID] = set()
        self._points: tuple[m.SourcePoint, ...] = ()
        self._init_lifecycle(alias or client.alias, server, opening_timeout_s, instance_id)

    def bind_admission(self, admit: Callable[[], bool]) -> None:
        """Install the session's single transport admission policy."""
        if self._bound:
            raise RuntimeError("Admission already bound")
        previous, stopped = self._client.admit, self._stopped
        self._client.admit = lambda: (previous is None or previous()) and admit()
        self._stopped = lambda: stopped() or not admit()
        self._bound = True

    def _poll(self, timeout_s: float | None):
        reply = self._client.poll(timeout_s=timeout_s)
        if isinstance(reply, wire.Reply):
            self._last_ping = self._clock()
        return reply

    def maintain(self, interval_s: float) -> tuple[m.Observation, ...] | None:
        """Service an idle connection and buffer the whole observed batch."""
        if self._clock() - self._last_ping < interval_s:
            return None
        reply = self._poll(interval_s)
        if isinstance(reply, wire.Reply):
            return self._ingest(reply.value)
        return (m.Gap(),) if isinstance(reply, wire.NoUsableReply) else ()

    def _remember(self, target: DebugTarget) -> UUID:
        for ref, previous in self._targets.items():
            if ref not in self._ended and wire.same_target(previous.target_id, target.target_id):
                old, new = previous.target_id, target.target_id
                enriched = replace(
                    old,
                    seance_id=old.seance_id or new.seance_id,
                    seance_no=old.seance_no if old.seance_no is not None else new.seance_no,
                    infobase_instance_id=old.infobase_instance_id or new.infobase_instance_id,
                    config_version=old.config_version or new.config_version,
                )
                self._targets[ref] = replace(target if target.target_type else previous,
                                             target_id=enriched)
                return ref
        ref = uuid4()
        self._targets[ref] = target
        return ref

    def _address(self, ref: UUID) -> TargetId:
        return self._targets[ref].target_id

    def _timeout(self, deadline: float | None = None) -> float | None:
        limits = [x for x in (self._opening_deadline, deadline) if x is not None]
        return max(0.0, min(limits) - self._clock()) if limits else None

    def _ingest(self, events: tuple[wire.Event, ...]) -> tuple[m.Observation, ...]:
        observations = []
        # Delay retiring ended references until all events in this batch are addressed.
        ended = set()
        for event in events:
            if isinstance(event, wire.Expression):
                continue
            target = event if isinstance(event, DebugTarget) else DebugTarget(event.target_id, "", "")
            for ref, previous in self._targets.items():
                if (ref not in self._ended and previous.target_id.id == target.target_id.id
                        and not wire.same_target(previous.target_id, target.target_id)):
                    observations.append(m.Lost(ref))
                    self._ended.add(ref)
            ref = self._remember(target)
            if isinstance(event, DebugTarget):
                observations.append(m.Discovered(ref))
            elif isinstance(event, StopEvent):
                observations.append(conversion.stopped(event, ref))
            else:
                ended.add(ref)
                observations.append(m.Lost(ref))
        self._ended.update(ended)
        return tuple(observations)

    def _blocked(self, target: UUID | None = None) -> m.NotSent | None:
        if self._opening_expired():
            return m.NotSent(m.Diagnostic("opening_timeout"))
        if self._stopped():
            return m.NotSent(m.Diagnostic("interrupted"))
        if target is not None and (target not in self._targets or target in self._ended):
            return m.NotSent(m.Diagnostic("target_unavailable"))
        return None

    def evaluate(self, frame: m.FrameAddress, expression: str,
                 options: m.EvalOptions = m.EvalOptions()) -> m.Outcome[m.Evaluation]:
        """Evaluate once. The same request owns every subsequent poll."""
        return self._calculate(frame, expression, options)

    def read_locals(self, frame: m.FrameAddress) -> m.Outcome[m.Locals]:
        """Read a single physical frame, accepting a valid empty list."""
        return self._calculate(frame, None, m.EvalOptions())

    def _calculate(self, frame, expression, options):
        if refusal := self._blocked(frame.target):
            return m.Outcome(refusal)
        key = uuid4()
        target = self._address(frame.target)
        page = options.start_index is not None
        if expression is None:
            decode = xml_codec.decode_locals
            first = self._client.locals(target, frame.level, key, timeout_s=self._timeout())
        else:
            decode = xml_codec.decode_evaluation
            first = self._client.evaluate(
                target, expression, key, stack_level=frame.level,
                max_text_size=options.max_text_size, start_index=options.start_index,
                page_size=options.page_size, timeout_s=self._timeout(),
            )
        if isinstance(first, (wire.NotSent, wire.Rejected)):
            return m.Outcome(conversion.result(first, None))
        if isinstance(first, wire.Reply) and first.value is not None:
            return m.Outcome(m.Completed(conversion.evaluation(first.value, page)))
        deadline = self._clock() + self._recovery if isinstance(first, wire.NoUsableReply) else None
        observed = []
        failure = "interrupted"
        while not self._stopped():
            budget = self._timeout(deadline)
            if budget == 0:
                failure = "recovery_expired"
                break
            reply = self._poll(budget)
            if not isinstance(reply, wire.Reply):
                if isinstance(reply, wire.NoUsableReply):
                    if m.Gap() not in observed:
                        observed.append(m.Gap())
                    if deadline is None:
                        deadline = self._clock() + self._recovery
                    continue
                failure = "poll_unavailable"
                break
            observed.extend(self._ingest(reply.value))
            responses = [e for e in reply.value
                         if isinstance(e, wire.Expression) and e.result_id == key]
            if responses:
                event = responses[0]
                if len(responses) > 1 or (event.target_id and not wire.same_target(event.target_id, target)):
                    failure = "ambiguous_result"
                    break
                try:
                    data = decode(event)
                except ValueError:
                    failure = "invalid_result"
                    break
                return m.Outcome(m.Completed(conversion.evaluation(data, page)), tuple(observed))
            if frame.target in self._ended:
                failure = "target_lost"
                break
        return m.Outcome(m.Unknown(m.Diagnostic(failure)), tuple(observed))

    def modify_value(self, frame: m.FrameAddress, path: m.ValuePath, expression: str) -> m.Outcome[m.Write]:
        """Write once. Only a direct correlated reply can settle this operation."""
        if refusal := self._blocked(frame.target):
            return m.Outcome(refusal)
        variable = path.root + "".join(
            f"[{key}]" if isinstance(key, int) else "." + key for key in path.elements
        )
        reply = self._client.modify(self._address(frame.target), variable, expression,
                                    uuid4(), stack_level=frame.level, timeout_s=self._timeout())
        if isinstance(reply, wire.Reply) and reply.value.error_occurred:
            return m.Outcome(m.Completed(m.WriteError(m.Diagnostic("write_failed"))))
        return m.Outcome(conversion.result(reply, m.Written()))

    def set_breakpoints(self, points: tuple[m.SourcePoint, ...]) -> m.Outcome[m.Installed]:
        """Install a complete physical set using the same acknowledgement rules everywhere."""
        if refusal := self._blocked():
            return m.Outcome(refusal)
        if not points:
            return m.Outcome(m.NotSent(m.Diagnostic("unsupported_empty_set")))
        reply = self._client.points(tuple(map(conversion.location, points)), timeout_s=self._timeout())
        if isinstance(reply, wire.Reply):
            self._points = points
        return m.Outcome(conversion.result(reply, m.Installed()))

    def continue_until_stop(self, target: m.TargetRef, expected: m.ExpectedTarget) -> m.Continuation:
        """Send at most one Continue and wait for a distinct expected stop."""
        refusal = self._blocked(target)
        if self._opening_expired():
            self._opening_failure = m.Diagnostic("opening_timeout")
            return m.Continuation(m.NotSent(self._opening_failure), None, end=m.End.OPENING_TIMEOUT)
        if refusal or not self._can_continue(target, expected):
            return m.Continuation(refusal or m.NotSent(m.Diagnostic("invalid_route")),
                                  None, end=m.End.NOT_SENT)
        reply = self._client.step(self._address(target), timeout_s=self._timeout())
        step = conversion.result(reply, m.Acknowledged())
        if isinstance(step, (m.NotSent, m.Rejected)):
            end = m.End.NOT_SENT if isinstance(step, m.NotSent) else m.End.REJECTED
            return m.Continuation(step, None, end=end)
        return self._wait(expected, step)

    def _wait(self, expected: m.ExpectedTarget, step: m.Result[m.Acknowledged]) -> m.Continuation:
        observed = []
        attachments = []

        def finish(end, stop=None):
            if self._opening_deadline is not None and stop is None:
                self._opening_failure = self._opening_failure or m.Diagnostic(end.value)
            return m.Continuation(step, stop, tuple(observed), tuple(attachments), end=end)

        while not self._stopped():
            if self._opening_expired():
                return finish(m.End.OPENING_TIMEOUT)
            reply = self._poll(self._timeout())
            if not isinstance(reply, wire.Reply):
                if isinstance(reply, wire.NoUsableReply):
                    observed.append(m.Gap())
                if self._opening_expired():
                    return finish(m.End.OPENING_TIMEOUT)
                if self._stopped() and isinstance(reply, wire.NotSent):
                    return finish(m.End.INTERRUPTED)
                return finish(m.End.LOST)

            batch = self._ingest(reply.value)
            observed.extend(batch)
            discovered = tuple(item for item in reply.value if isinstance(item, DebugTarget))
            attachments.extend(self._arrivals(expected, discovered, batch))
            stops = [item for item in batch if isinstance(item, m.Stopped)
                     and self._matches(expected, self._address(item.stop.target))]
            lost = any(isinstance(item, m.Lost)
                       and self._matches(expected, self._address(item.target)) for item in batch)
            if lost or len(stops) > 1 or any(item.stop.target in self._ended for item in stops):
                return finish(m.End.LOST)
            if self._opening_expired():
                return finish(m.End.OPENING_TIMEOUT)
            if stops:
                observed.remove(stops[0])
                return finish(m.End.STOPPED, stops[0].stop)
            if self._opening_failure is not None:
                return finish(m.End.LOST)
        return finish(m.End.INTERRUPTED)
