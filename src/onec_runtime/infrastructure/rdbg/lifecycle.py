"""Bootstrap and control operations of the single RDBG session."""

from __future__ import annotations

from collections.abc import Callable
from math import isfinite
from uuid import UUID

from onec_runtime.application.debugger.models import (
    Accepted, Applied, Arrival, Attached, Attachment, Binding, BoundServer,
    Cleared, Completed, Detached, Diagnostic, Disconnection, Exact, ExpectedTarget,
    Gap, LaunchClient, Lost, NotSent, Observation, Preparation, Presence, Registered, Skipped,
    SourcePoint, TargetRef, Termination, Unknown, Verified,
)
from onec_runtime.rdbg.models import DebugTarget, TargetId

from . import messages as wire
from .conversion import result


_DEFAULT_OPENING_SECONDS = 150.0
_CLEANUP_SECONDS = 10.0


class Lifecycle:
    """Session methods sharing the event reader, address table and confirmed points."""

    def _init_lifecycle(
        self, alias: str, server: bool, opening_timeout_s: float | None,
        instance_id: UUID | None = None,
    ) -> None:
        if opening_timeout_s is not None and not isfinite(opening_timeout_s):
            raise ValueError("Opening timeout must be finite")
        self._opening_deadline = (
            None if opening_timeout_s is None else self._clock() + opening_timeout_s
        )
        self._opening_failure: Diagnostic | None = None
        self._alias = alias.casefold()
        self._instance_id = instance_id
        self._server_mode = server
        self._server_type = "Server" if server else "ServerEmulation"
        self._baseline: set[UUID] = set()
        self._owns_ui = False
        self._links: dict[TargetRef, TargetId] = {}
        self._prepared = False
        self._pending_client: DebugTarget | None = None
        self._candidate: TargetId | None = None
        self._bound_client: TargetRef | None = None
        self._bound_server: TargetId | None = None

    def _opening_expired(self) -> bool:
        return self._opening_deadline is not None and self._clock() >= self._opening_deadline

    def finish_opening(self) -> None:
        """Release the launch budget when the application hands off a verified stop."""
        self._opening_deadline = None

    def _opening_call[T](self, operation: Callable[..., wire.Exchange[T]], *args) -> wire.Exchange[T]:
        if self._opening_expired():
            return wire.NotSent("opening_timeout")
        if self._stopped():
            return wire.NotSent("interrupted")
        return operation(*args, timeout_s=self._timeout())

    def prepare(self, initial_points: tuple[SourcePoint, ...]) -> Preparation:
        """Register this UI and establish the pre-launch baseline before settings."""
        if self._opening_deadline is None:
            self._opening_deadline = self._clock() + _DEFAULT_OPENING_SECONDS
        baseline = settings = auto = points = check = Skipped()
        observations = ()
        ui = result(self._opening_call(self._client.attach_ui), Registered())
        self._owns_ui = isinstance(ui, (Completed, Unknown))
        if isinstance(ui, Completed):
            if self._server_mode:
                snapshot = self._opening_call(self._client.targets)
                baseline = result(snapshot, Verified())
                if isinstance(snapshot, wire.Reply):
                    self._baseline = {target.target_id.id for target in snapshot.value.targets}
            if isinstance(baseline, (Skipped, Completed)):
                settings = result(self._opening_call(self._client.init, not self._server_mode), Applied())
        if isinstance(settings, Completed):
            kinds = ("ManagedClient",) if self._server_mode else (self._server_type, "ManagedClient")
            auto = result(self._opening_call(self._client.auto_attach, kinds), Applied())
        if isinstance(auto, Completed):
            points = self.set_breakpoints(initial_points).result
        if isinstance(points, Completed):
            probe = self._opening_call(self._poll)
            check = result(probe, Verified())
            if isinstance(probe, wire.Reply):
                observations = self._ingest(probe.value)
            elif isinstance(probe, wire.NoUsableReply):
                observations = (Gap(),)
        self._prepared = isinstance(check, Completed)
        return Preparation(ui, baseline, settings, auto, points, check, observations)

    def wait_for_stop(self, expected: LaunchClient) -> Arrival:
        """Use the normal event reader for the first stop, without issuing a step."""
        if not self._prepared or self._opening_failure:
            return Arrival(NotSent(self._opening_failure or Diagnostic("not_prepared")))
        waiting = self._wait(expected, NotSent(Diagnostic("no_step")))
        if waiting.stop is None:
            self._opening_failure = self._opening_failure or Diagnostic(waiting.end.value)
            stop = Unknown(self._opening_failure)
        else:
            stop = Completed(waiting.stop)
        return Arrival(stop, waiting.attachments, waiting.observations)

    def _eligible(self, target: DebugTarget, kind: str) -> bool:
        address = target.target_id
        return (
            target.target_type == kind
            and address.infobase_alias.casefold() == self._alias
            and address.id not in self._baseline
            and (self._instance_id is None or address.infobase_instance_id in (None, self._instance_id))
        )

    def _related_server(self, target: DebugTarget) -> bool:
        return (
            self._bound_client is not None
            and self._eligible(target, self._server_type)
            and target.target_id.seance_id == self._candidate.seance_id
        )

    def _launch_candidate(self, discovered: tuple[DebugTarget, ...]) -> DebugTarget | None:
        for item in discovered:
            if not self._eligible(item, "ManagedClient"):
                continue
            if self._pending_client and not wire.same_target(self._pending_client.target_id, item.target_id):
                self._opening_failure = Diagnostic("ambiguous_client")
                return None
            self._pending_client = item
        if self._pending_client is None:
            return None
        if not self._server_mode:
            return self._pending_client
        snapshot = self._opening_call(self._client.targets)
        if not isinstance(snapshot, wire.Reply):
            self._opening_failure = Diagnostic("unverified_registry")
            return None
        current = [item for item in snapshot.value.targets if self._eligible(item, "ManagedClient")]
        if not current:
            # Keep the notice while the debugger's shared registry catches up.
            return None
        if len(current) > 1 or not wire.same_target(self._pending_client.target_id, current[0].target_id):
            self._opening_failure = Diagnostic("ambiguous_client")
            return None
        if current[0].target_id.seance_id is None:
            self._opening_failure = Diagnostic("missing_session")
            return None
        return current[0]

    def _arrivals(
        self, expected: ExpectedTarget, discovered: tuple[DebugTarget, ...],
        batch: tuple[Observation, ...] = (),
    ) -> tuple[Attachment, ...]:
        """Only launch and bound-server discovery can consume an attachment grant."""
        if self._opening_deadline is None or self._opening_failure or self._opening_expired():
            return ()
        if isinstance(expected, LaunchClient) and self._candidate is None:
            candidate = self._launch_candidate(discovered)
            if candidate is None:
                return ()
            self._candidate = candidate.target_id
        elif (
            isinstance(expected, BoundServer) and expected.client == self._bound_client
            and self._bound_server is None
        ):
            servers = {item.target_id: item for item in discovered if self._related_server(item)}
            if len(servers) > 1:
                self._opening_failure = Diagnostic("ambiguous_server")
                return ()
            if not servers:
                return ()
            candidate = next(iter(servers.values()))
            self._bound_server = candidate.target_id
        else:
            return ()
        if any(isinstance(event, Lost) and wire.same_target(self._address(event.target), candidate.target_id)
               for event in batch):
            self._opening_failure = Diagnostic("target_ended")
            return ()
        return (self._attach(candidate),)

    def _attach(self, target: DebugTarget) -> Attachment:
        ref = self._remember(target)
        first = link = points = Skipped()
        if self._server_mode:
            first = result(self._opening_call(self._client.clear_first_break), Cleared())
        if isinstance(first, (Skipped, Completed)):
            link = result(self._opening_call(self._client.attach_target, target.target_id), Attached())
            if isinstance(link, (Completed, Unknown)):
                self._links[ref] = target.target_id
        if isinstance(link, Completed):
            points = self.set_breakpoints(self._points).result
        if not isinstance(points, Completed):
            self._opening_failure = Diagnostic("attachment_failed")
        return Attachment(ref, first, link, points)

    def _matches(self, expected: ExpectedTarget, target: TargetId) -> bool:
        if isinstance(expected, Exact):
            known = self._targets.get(expected.target)
            return known is not None and known.target_id == target
        if isinstance(expected, LaunchClient):
            return self._candidate is not None and wire.same_target(self._candidate, target)
        return (expected.client == self._bound_client and self._bound_server is not None
                and wire.same_target(self._bound_server, target))

    def _can_continue(self, target: TargetRef, expected: ExpectedTarget) -> bool:
        if self._opening_failure is not None:
            return False
        if isinstance(expected, BoundServer):
            return self._opening_deadline is not None and expected.client == self._bound_client == target
        if not isinstance(expected, Exact) or expected.target != target:
            return False
        if self._opening_deadline is None:
            return True
        return self._bound_server == self._address(target)

    def bind_client(self, client: TargetRef) -> Binding:
        """Accept the application's launch check and find already registered servers."""
        if (
            self._opening_failure or self._opening_deadline is None or self._candidate is None
            or client in self._ended or self._links.get(client) != self._candidate
        ):
            return Binding(client, NotSent(Diagnostic("unverified_client")), Skipped())
        self._bound_client = client
        self._instance_id = self._candidate.infobase_instance_id or self._instance_id
        auto = registry = Skipped()
        attachments = ()
        if self._server_mode:
            kinds = (self._server_type, "ManagedClient")
            auto = result(self._opening_call(self._client.auto_attach, kinds), Applied())
        if isinstance(auto, (Skipped, Completed)):
            snapshot = self._opening_call(self._client.targets)
            registry = result(snapshot, Verified())
            if isinstance(snapshot, wire.Reply):
                attachments = self._arrivals(BoundServer(client), snapshot.value.targets)
                if not attachments and self._opening_failure:
                    registry = Unknown(self._opening_failure)
        if not isinstance(registry, Completed):
            self._opening_failure = Diagnostic("binding_failed")
        return Binding(client, auto, registry, attachments)

    def _controls(self, target: TargetRef) -> bool:
        return (
            self._server_mode and self._bound_client is not None
            and (target == self._bound_client or (
                self._bound_server is not None and self._links.get(target) == self._bound_server
            ))
        )

    def _server_authority(self, item: DebugTarget) -> bool:
        """Require positive evidence from a fresh registry before termination."""
        address = item.target_id
        if not self._related_server(item) or (
            self._instance_id is not None and address.infobase_instance_id != self._instance_id
        ):
            return False
        if self._bound_server is not None and address.id == self._bound_server.id:
            if not wire.same_target(self._bound_server, address):
                return False
        for ref, target in self._targets.items():
            known = target.target_id
            if ref not in self._ended and known.id == address.id:
                return (wire.same_target(known, address)
                        and (known.seance_no is None or address.seance_no == known.seance_no)
                        and (known.infobase_instance_id is None
                             or address.infobase_instance_id == known.infobase_instance_id))
        return True

    def _presence(self, snapshot: wire.Exchange[wire.Registry]) -> Presence:
        if not isinstance(snapshot, wire.Reply):
            return Presence.UNVERIFIED
        presence = Presence.ABSENT
        for item in snapshot.value.targets:
            if self._server_authority(item) or (
                item.target_type == "ManagedClient" and item.target_id == self._candidate
            ):
                return Presence.PRESENT
            # A partial record can match a known subject without proving its session.
            if self._related_server(item) or any(
                address and item.target_id.id == address.id
                for address in (self._candidate, self._bound_server)
            ):
                presence = Presence.UNVERIFIED
        return presence

    def terminate_bound_session(self, target: TargetRef) -> Termination:
        """Terminate server subjects first, then rediscover the exact client."""
        if not self._controls(target):
            return Termination((), Presence.UNVERIFIED)
        requests = []
        deadline = self._clock() + _CLEANUP_SECONDS
        snapshot = self._client.targets(timeout_s=deadline - self._clock())
        if not isinstance(snapshot, wire.Reply):
            return Termination((), Presence.UNVERIFIED)
        servers = [item for item in snapshot.value.targets if self._server_authority(item)]
        for server in servers:
            ref = self._remember(server)
            response = self._client.terminate(server, snapshot.value, timeout_s=deadline - self._clock())
            requests.append((ref, result(response, Accepted())))
        if servers:
            snapshot = self._client.targets(timeout_s=deadline - self._clock())
            if not isinstance(snapshot, wire.Reply):
                return Termination(tuple(requests), Presence.UNVERIFIED)
        for item in snapshot.value.targets:
            if item.target_type == "ManagedClient" and item.target_id == self._candidate:
                response = self._client.terminate(item, snapshot.value, timeout_s=deadline - self._clock())
                requests.append((self._bound_client, result(response, Accepted())))
                snapshot = self._client.targets(timeout_s=deadline - self._clock())
                break
        return Termination(tuple(requests), self._presence(snapshot))

    def observe_termination(self, target: TargetRef) -> Termination:
        """Only a fresh, valid registry can prove the whole binding absent."""
        if not self._controls(target):
            return Termination((), Presence.UNVERIFIED)
        snapshot = self._client.targets(timeout_s=_CLEANUP_SECONDS)
        return Termination((), self._presence(snapshot))

    def disconnect(self) -> Disconnection:
        """Release possible and confirmed links independently of target termination."""
        targets = []
        deadline = self._clock() + _CLEANUP_SECONDS
        for ref, address in tuple(self._links.items()):
            reply = self._client.attach_target(address, attach=False, timeout_s=deadline - self._clock())
            detached = result(reply, Detached())
            targets.append((ref, detached))
            if isinstance(detached, Completed):
                del self._links[ref]
        ui = Skipped()
        if self._owns_ui:
            ui = result(self._client.detach_ui(timeout_s=deadline - self._clock()), Detached())
            if isinstance(ui, Completed):
                self._owns_ui = False
        return Disconnection(tuple(targets), ui)
