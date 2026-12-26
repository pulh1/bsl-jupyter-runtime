"""Correlate one logical debugger operation at a time in a single live UI."""
from __future__ import annotations

from collections.abc import Callable
from math import isfinite
from time import monotonic
from typing import overload
from uuid import UUID, uuid4

from onec_runtime.application.debugger import models as m
from onec_runtime.rdbg.models import EvaluationResult, LocalVariablesResult

from . import conversion, messages as wire, xml_codec
from .client import RdbgClient
from .lifecycle import TargetTable


_DEFAULT_OPENING_SECONDS = 150.0
_CLEANUP_SECONDS = 10.0


class RdbgSession:
    """Single reader and owner of protocol progress, including late replies."""

    def __init__(self, client: RdbgClient, *, alias: str | None = None,
                 opening_timeout_s: float | None = None,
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
        self._points: tuple[m.SourcePoint, ...] = ()
        self._targets = TargetTable(alias or client.alias, instance_id)
        if opening_timeout_s is not None and not isfinite(opening_timeout_s):
            raise ValueError("Opening timeout must be finite")
        self._opening_deadline = (
            None if opening_timeout_s is None else self._clock() + opening_timeout_s
        )
        self._opening_failure: m.Diagnostic | None = None
        self._owns_ui = False
        self._links: dict[m.TargetRef, None] = {}
        self._first: m.FirstTarget | None = None
        self._watched: tuple[str, ...] = ()
        self._pending: m.TargetRef | None = None
        self._initial: m.TargetRef | None = None
        self._related: m.TargetRef | None = None

    def bind_admission(self, admit: Callable[[], bool]) -> None:
        """Install the session's single transport admission policy."""
        if self._bound:
            raise RuntimeError("Admission already bound")
        previous, stopped = self._client.admit, self._stopped
        self._client.admit = lambda: (previous is None or previous()) and admit()
        self._stopped = lambda: stopped() or not admit()
        self._bound = True

    def _poll(self, timeout_s: float | None) -> wire.Exchange[tuple[wire.Event, ...]]:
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
            return self._targets.ingest(reply.value)
        return (m.Gap(),) if isinstance(reply, wire.NoUsableReply) else ()

    def _timeout(self, deadline: float | None = None) -> float | None:
        limits = [x for x in (self._opening_deadline, deadline) if x is not None]
        return max(0.0, min(limits) - self._clock()) if limits else None

    def _blocked(self, target: UUID | None = None) -> m.NotSent | None:
        if self._opening_expired():
            return m.NotSent(m.Diagnostic("opening_timeout"))
        if self._stopped():
            return m.NotSent(m.Diagnostic("interrupted"))
        if target is not None and not self._targets.available(target):
            return m.NotSent(m.Diagnostic("target_unavailable"))
        return None

    def evaluate(self, frame: m.FrameAddress, expression: str,
                 options: m.EvalOptions = m.EvalOptions()) -> m.Outcome[m.Evaluation]:
        """Evaluate once. The same request owns every subsequent poll."""
        return self._calculate(frame, expression, options)

    def read_locals(self, frame: m.FrameAddress) -> m.Outcome[m.Locals]:
        """Read a single physical frame, accepting a valid empty list."""
        return self._calculate(frame, None, m.EvalOptions())

    @overload
    def _calculate(self, frame: m.FrameAddress, expression: str, options: m.EvalOptions
                   ) -> m.Outcome[m.Evaluation]: ...

    @overload
    def _calculate(self, frame: m.FrameAddress, expression: None, options: m.EvalOptions
                   ) -> m.Outcome[m.Locals]: ...

    def _calculate(self, frame: m.FrameAddress, expression: str | None, options: m.EvalOptions
                   ) -> m.Outcome[m.Evaluation | m.Locals]:
        if refusal := self._blocked(frame.target):
            return m.Outcome(refusal)
        key = uuid4()
        target = self._targets.address(frame.target)
        page = options.start_index is not None
        decode: Callable[[wire.Expression], EvaluationResult | LocalVariablesResult]
        first: wire.Exchange[EvaluationResult | LocalVariablesResult | None]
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
            return m.Outcome(conversion.failure(first))
        if isinstance(first, wire.Reply) and first.value is not None:
            return m.Outcome(m.Completed(conversion.evaluation(first.value, page)))
        deadline = self._clock() + self._recovery if isinstance(first, wire.NoUsableReply) else None
        observed: list[m.Observation] = []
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
            observed.extend(self._targets.ingest(reply.value))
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
            if frame.target in self._targets.ended:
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
        reply = self._client.modify(self._targets.address(frame.target), variable, expression,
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

    def continue_until_stop(self, target: m.TargetRef) -> m.Continuation:
        """Continue only the addressed target, with no attachment grant."""
        if self._opening_deadline is not None and target != self._related:
            return self._refused("invalid_route")
        return self._continue(target, m.Exact(target), [])

    def _refused(self, reason: str) -> m.Continuation:
        end = m.End.NOT_SENT
        if self._opening_expired():
            self._opening_failure = m.Diagnostic("opening_timeout")
            end = m.End.OPENING_TIMEOUT
        return m.Continuation(m.NotSent(self._opening_failure or m.Diagnostic(reason)), None, end=end)

    def _continue(self, target: m.TargetRef, expected: m.Selection,
                  attachments: list[m.Attachment]) -> m.Continuation:
        refusal = self._blocked(target)
        if self._opening_failure or refusal:
            return self._refused(refusal.reason.kind if refusal else "invalid_route")
        reply = self._client.step(self._targets.address(target), timeout_s=self._timeout())
        step = conversion.result(reply, m.Acknowledged())
        if isinstance(step, (m.NotSent, m.Rejected)):
            end = m.End.NOT_SENT if isinstance(step, m.NotSent) else m.End.REJECTED
            return m.Continuation(step, None, end=end)
        return self._wait(expected, step, attachments)

    def _wait(self, expected: m.FirstTarget | m.Selection, step: m.Result[m.Acknowledged],
              attachments: list[m.Attachment]) -> m.Continuation:
        observed: list[m.Observation] = []
        pending: dict[m.TargetRef, list[m.Stopped]] = {}

        def finish(end, stop=None):
            if self._opening_deadline is not None and stop is None:
                self._opening_failure = self._opening_failure or m.Diagnostic(end.value)
            return m.Continuation(step, stop, tuple(observed), end=end)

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

            batch = self._targets.ingest(reply.value)
            observed.extend(batch)
            for event in batch:
                if isinstance(event, m.Stopped):
                    pending.setdefault(event.stop.target, []).append(event)
            if self._opening_expired():
                return finish(m.End.OPENING_TIMEOUT)
            ref = (expected.target if isinstance(expected, m.Exact)
                   else self._discover(expected, batch, attachments))
            if self._opening_expired():
                return finish(m.End.OPENING_TIMEOUT)
            if self._opening_failure or ref in self._targets.ended:
                return finish(m.End.LOST)
            if ref is None:
                continue
            stops = pending.get(ref, [])
            if len(stops) > 1:
                return finish(m.End.LOST)
            if stops:
                observed.remove(stops[0])
                return finish(m.End.STOPPED, stops[0].stop)
        return finish(m.End.INTERRUPTED)

    def _opening_expired(self) -> bool:
        return self._opening_deadline is not None and self._clock() >= self._opening_deadline

    def finish_opening(self) -> None:
        """Release the startup budget after the verified service stop."""
        self._opening_deadline = None

    def _opening_call[T](self, operation: Callable[..., wire.Exchange[T]], *args) -> wire.Exchange[T]:
        if self._opening_expired():
            return wire.NotSent("opening_timeout")
        if self._stopped():
            return wire.NotSent("interrupted")
        return operation(*args, timeout_s=self._timeout())

    def prepare(self, initial_points: tuple[m.SourcePoint, ...], first: m.FirstTarget,
                also_watch: tuple[str, ...] = ()) -> m.Preparation:
        """Configure one UI, including any required registry baseline, before launch."""
        if self._opening_deadline is None:
            self._opening_deadline = self._clock() + _DEFAULT_OPENING_SECONDS
        baseline: m.Step[m.Verified] = m.Skipped()
        settings: m.Step[m.Applied] = m.Skipped()
        auto: m.Step[m.Applied] = m.Skipped()
        points: m.Step[m.Installed] = m.Skipped()
        check: m.Step[m.Verified] = m.Skipped()
        observations: tuple[m.Observation, ...] = ()
        ui = conversion.result(self._opening_call(self._client.attach_ui), m.Registered())
        self._owns_ui = isinstance(ui, (m.Completed, m.Unknown))
        if isinstance(ui, m.Completed):
            if isinstance(first, m.New):
                snapshot = self._opening_call(self._client.targets)
                baseline = conversion.result(snapshot, m.Verified())
                if isinstance(snapshot, wire.Reply):
                    self._targets.baseline = {item.target_id.id for item in snapshot.value.targets}
            if isinstance(baseline, (m.Skipped, m.Completed)):
                settings = conversion.result(self._opening_call(self._client.init, isinstance(first, m.Only)), m.Applied())
        if isinstance(settings, m.Completed):
            self._watched = tuple(dict.fromkeys((*also_watch, first.kind)))
            auto = conversion.result(self._opening_call(self._client.auto_attach, self._watched), m.Applied())
        if isinstance(auto, m.Completed):
            points = self.set_breakpoints(initial_points).result
        if isinstance(points, m.Completed):
            probe = self._opening_call(self._poll)
            check = conversion.result(probe, m.Verified())
            if isinstance(probe, wire.Reply):
                observations = self._targets.ingest(probe.value)
                if refusal := self._blocked():
                    return m.Preparation(ui, baseline, settings, auto, points, check, observations,
                                         blocked=refusal.reason)
                self._first = first
            elif isinstance(probe, wire.NoUsableReply):
                observations = (m.Gap(),)
        return m.Preparation(ui, baseline, settings, auto, points, check, observations)

    def wait_for_stop(self) -> m.Arrival:
        """Await the configured first stop, retaining it if discovery lags behind."""
        if self._first is None or self._opening_failure or self._initial is not None:
            return m.Arrival(m.NotSent(self._opening_failure or m.Diagnostic("not_prepared")))
        attachments: list[m.Attachment] = []
        waiting = self._wait(self._first, m.NotSent(m.Diagnostic("no_step")), attachments)
        stop: m.Result[m.Stop]
        if waiting.stop is None:
            self._opening_failure = self._opening_failure or m.Diagnostic(waiting.end.value)
            stop = m.Unknown(self._opening_failure)
        else:
            stop = m.Completed(waiting.stop)
        return m.Arrival(stop, tuple(attachments), waiting.observations)

    def _attach(self, ref: m.TargetRef) -> m.Attachment:
        first: m.Step[m.Cleared] = m.Skipped()
        link: m.Step[m.Attached] = m.Skipped()
        points: m.Step[m.Installed] = m.Skipped()
        if isinstance(self._first, m.New):
            first = conversion.result(self._opening_call(self._client.clear_first_break), m.Cleared())
        if isinstance(first, (m.Skipped, m.Completed)):
            link = conversion.result(self._opening_call(self._client.attach_target, self._targets.address(ref)), m.Attached())
            if isinstance(link, (m.Completed, m.Unknown)):
                self._links[ref] = None
        if isinstance(link, m.Completed):
            points = self.set_breakpoints(self._points).result
        if not isinstance(points, m.Completed):
            self._opening_failure = m.Diagnostic("attachment_failed")
        return m.Attachment(ref, first, link, points)

    def _discover_first(self, expected: m.FirstTarget, notices: tuple[m.TargetRef, ...]) -> m.TargetRef | None:
        candidates = {ref for ref in notices if self._targets.eligible(self._targets.target(ref), expected.kind)}
        if self._pending is not None:
            # A stop can refine a sparse notice before the registry sees it.
            if not self._targets.eligible(self._targets.target(self._pending), expected.kind):
                self._opening_failure = m.Diagnostic("conflicting_first")
                return None
            candidates.add(self._pending)
        if not candidates:
            return None
        if len(candidates) > 1:
            self._opening_failure = m.Diagnostic("ambiguous_first")
            return None
        ref, = candidates
        self._pending = ref
        if ref in self._targets.ended:
            self._opening_failure = m.Diagnostic("target_ended")
            return None
        if self._initial is not None:
            return ref
        if isinstance(expected, m.Only):
            return self._targets.first(self._targets.target(ref))
        snapshot = self._opening_call(self._client.targets)
        if not isinstance(snapshot, wire.Reply):
            self._opening_failure = m.Diagnostic("unverified_registry")
            return None
        address = self._targets.address(ref)
        current = [item for item in snapshot.value.targets if self._targets.eligible(item, expected.kind)]
        if not current and not any(t.target_id.id == address.id for t in snapshot.value.targets):
            return None
        if len(current) != 1 or not wire.same_target(address, current[0].target_id):
            self._opening_failure = m.Diagnostic("ambiguous_first")
            return None
        if current[0].target_id.seance_id is None:
            self._opening_failure = m.Diagnostic("missing_session")
            return None
        return self._targets.first(current[0])

    def _discover_related(self, expected: m.Related, registry: wire.Registry | None = None) -> m.TargetRef | None:
        try:
            ref = self._targets.related(expected, registry.targets if registry else ())
        except ValueError as failure:
            self._opening_failure = m.Diagnostic(str(failure))
            return None
        if self._related is not None and ref != self._related:
            self._opening_failure = m.Diagnostic("related_target_lost")
            return None
        return ref

    def _discover(self, expected: m.FirstTarget | m.Related, batch: tuple[m.Observation, ...],
                  attachments: list[m.Attachment]) -> m.TargetRef | None:
        notices = tuple(e.target for e in batch if isinstance(e, m.Discovered))
        if isinstance(expected, m.Related):
            if expected.source in self._targets.ended:
                self._opening_failure = m.Diagnostic("source_lost")
                return None
            ref = self._discover_related(expected)
            if ref is not None and self._related is None:
                self._related = ref
                attachments.append(self._attach(ref))
            return self._related
        ref = self._discover_first(expected, notices)
        if ref is not None and self._initial is None:
            self._initial = ref
            attachments.append(self._attach(ref))
        return self._initial

    def continue_to_related(self, source: m.TargetRef, kind: str) -> m.Transition:
        """Resolve the related target before or after one step, under one deadline."""
        auto: m.Step[m.Applied] = m.Skipped()
        registry: m.Step[m.Verified] = m.Skipped()
        attachments: list[m.Attachment] = []
        expected = m.Related(source, kind)
        if (self._opening_deadline is None or self._opening_failure or source != self._initial
                or self._related is not None or source in self._targets.ended or self._targets.address(source).seance_id is None):
            return m.Transition(auto, registry, (), self._refused("invalid_route"))
        if kind not in self._watched:
            self._watched = (kind, *self._watched)
            auto = conversion.result(self._opening_call(self._client.auto_attach, self._watched), m.Applied())
        if isinstance(auto, (m.Skipped, m.Completed)):
            snapshot = self._opening_call(self._client.targets)
            registry = conversion.result(snapshot, m.Verified())
            if isinstance(snapshot, wire.Reply):
                ref = self._discover_related(expected, snapshot.value)
                if self._opening_failure:
                    registry = m.Unknown(self._opening_failure)
                elif ref is not None:
                    self._related = ref
                    attachments.append(self._attach(ref))
        if not isinstance(registry, m.Completed):
            self._opening_failure = self._opening_failure or m.Diagnostic("binding_failed")
        continuation = self._continue(source, expected, attachments)
        return m.Transition(auto, registry, tuple(attachments), continuation)

    def terminate(self, selection: m.Selection) -> m.Termination:
        """Select against a fresh snapshot and preserve each irreversible request."""
        deadline = self._clock() + _CLEANUP_SECONDS
        snapshot = self._client.targets(timeout_s=deadline - self._clock())
        if not isinstance(snapshot, wire.Reply):
            return m.Termination((), m.Presence.UNVERIFIED)
        targets = self._targets.select((selection,), snapshot.value)
        if targets is None:
            return m.Termination((), m.Presence.UNVERIFIED)
        if not targets:
            return m.Termination((), m.Presence.ABSENT)
        requests = []
        for item in targets:
            ref = self._targets.remember(item)
            response = self._client.terminate(item, snapshot.value, timeout_s=deadline - self._clock())
            outcome = conversion.result(response, m.Accepted())
            requests.append((ref, outcome))
            if not isinstance(outcome, m.Completed):
                break
        presence = self._observe((selection,), deadline - self._clock())
        return m.Termination(tuple(requests), presence)

    def _observe(self, selections: tuple[m.Selection, ...], timeout: float) -> m.Presence:
        snapshot = self._client.targets(timeout_s=timeout)
        if not isinstance(snapshot, wire.Reply) or not selections:
            return m.Presence.UNVERIFIED
        matches = self._targets.select(selections, snapshot.value)
        if matches is None:
            return m.Presence.UNVERIFIED
        return m.Presence.PRESENT if matches else m.Presence.ABSENT

    def observe_termination(self, selections: tuple[m.Selection, ...]) -> m.Termination:
        """Observe all selections in a single snapshot without repeating any request."""
        return m.Termination((), self._observe(selections, _CLEANUP_SECONDS))

    def disconnect(self) -> m.Disconnection:
        """Release possible and confirmed links independently of target termination."""
        targets = []
        deadline = self._clock() + _CLEANUP_SECONDS
        for ref in tuple(self._links):
            reply = self._client.attach_target(self._targets.address(ref), attach=False, timeout_s=deadline - self._clock())
            detached = conversion.result(reply, m.Detached())
            targets.append((ref, detached))
            if isinstance(detached, m.Completed):
                del self._links[ref]
        ui: m.Step[m.Detached] = m.Skipped()
        if self._owns_ui:
            ui = conversion.result(self._client.detach_ui(timeout_s=deadline - self._clock()), m.Detached())
            if isinstance(ui, m.Completed):
                self._owns_ui = False
        return m.Disconnection(tuple(targets), ui)
