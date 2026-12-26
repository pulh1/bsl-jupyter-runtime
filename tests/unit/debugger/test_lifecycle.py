"""Exercise launch and cleanup over synthetic HTTP responses."""

from collections import defaultdict, deque
from uuid import UUID
from xml.etree import ElementTree

import httpx
import pytest

from onec_runtime.application.debugger.models import (
    BoundServer, Completed, Detached, Discovered, End, Exact, LaunchClient,
    ModuleAddress, NotSent, Presence, Skipped, SourcePoint, Unknown,
)
from onec_runtime.infrastructure.rdbg.client import RdbgClient
from onec_runtime.infrastructure.rdbg.session import RdbgSession
from onec_runtime.infrastructure.rdbg.transport import RdbgTransport


POINT = SourcePoint(ModuleAddress("ExtensionModule", "", UUID(int=5), UUID(int=6), "Demo"), 8)
POLL = "pingDebugUIParams"
REGISTRY = "getDbgAllTargetStates"
LINK = "attachDetachDbgTargets"
KILL = "terminateDbgTarget"


def identity(number, kind="ManagedClient", seance=42, instance=77):
    return (
        f"<targetID><id>{UUID(int=number)}</id><infoBaseAlias>Demo</infoBaseAlias>"
        f"<seanceId>{UUID(int=seance)}</seanceId>"
        f"<infoBaseInstanceID>{UUID(int=instance)}</infoBaseInstanceID>"
        f"<targetType>{kind}</targetType></targetID>"
    )


CLIENT = identity(1)
OLD = identity(2, seance=41)
SERVER = identity(3, "Server")
FILE = identity(4, "ServerEmulation")


def registry(*targets):
    items = "".join(
        f"<item>{target}<state>Stopped</state><stateNum>1</stateNum></item>" for target in targets
    )
    return f"<response>{items}</response>".encode()


def events(*starts, stop=None):
    body = "".join(f"<result><cmdID>targetStarted</cmdID>{target}</result>" for target in starts)
    if stop:
        body += (
            f"<result><cmdID>callStackFormed</cmdID>{stop}"
            "<callStack><moduleID><type>ExtensionModule</type><extensionName>Demo</extensionName>"
            f"<objectID>{UUID(int=5)}</objectID><propertyID>{UUID(int=6)}</propertyID>"
            "</moduleID><lineNo>8</lineNo></callStack></result>"
        )
    return f"<response>{body}</response>".encode()


class Debugger:
    def __init__(self, *, server=True):
        self.now = 0
        self.calls = []
        self.bodies = defaultdict(list)
        self.responses = defaultdict(deque)
        ui = UUID(int=20)
        wire = RdbgTransport("localhost", 1, ui, http_transport=httpx.MockTransport(self.respond))
        self.session = RdbgSession(
            RdbgClient(wire, "demo", ui), server=server, instance_id=UUID(int=77),
            clock=lambda: self.now, opening_timeout_s=100,
        )

    def respond(self, request):
        self.now += 1
        command = request.url.params["cmd"]
        self.calls.append(command)
        self.bodies[command].append(request.content)
        replies = self.responses[command]
        response = replies.popleft() if replies else b""
        if callable(response):
            response = response(self)
        if response is None:
            raise httpx.ReadTimeout("lost response")
        return httpx.Response(200, content=response)

    def prepare(self):
        self.responses[REGISTRY].append(registry(OLD))
        prep = self.session.prepare((POINT,))
        assert isinstance(prep.check, Completed)
        return prep

    def launch(self):
        self.prepare()
        self.responses[REGISTRY].append(registry(CLIENT, OLD, SERVER))
        self.responses[POLL].append(events(OLD, SERVER, CLIENT, stop=CLIENT))
        arrival = self.session.wait_for_stop(LaunchClient())
        assert isinstance(arrival.stop, Completed)
        assert [a.target for a in arrival.attachments] == [arrival.stop.value.target]
        assert "step" not in self.calls
        return arrival.stop.value.target

    def bind(self):
        client = self.launch()
        self.responses[REGISTRY].append(registry(CLIENT, SERVER, identity(9, "Server", seance=99)))
        binding = self.session.bind_client(client)
        assert len(binding.attachments) == 1
        assert isinstance(binding.attachments[0].points, Completed)
        return client, binding.attachments[0].target


def test_preexisting_client_and_early_server_then_exact_without_automatic_link():
    d = Debugger()
    client, server = d.bind()
    assert d.calls[:3] == ["attachDebugUI", REGISTRY, "initSettings"]
    assert str(UUID(int=1)).encode() in d.bodies[LINK][0]
    assert str(UUID(int=3)).encode() in d.bodies[LINK][1]
    d.responses[POLL].extend([events(stop=SERVER), events(identity(8), stop=SERVER)])
    entry = d.session.continue_until_stop(client, BoundServer(client))
    assert entry.stop.target == server
    service = d.session.continue_until_stop(server, Exact(server))
    assert service.stop.target == server
    assert isinstance(service.observations[0], Discovered)
    assert d.calls.count("step") == 2
    assert d.calls.count(LINK) == 2
    assert d.calls.count("setBreakpoints") == 3


@pytest.mark.parametrize("started,fresh", [
    ((CLIENT, identity(7)), registry(CLIENT)),
    ((CLIENT,), registry(CLIENT, identity(7))),
    ((CLIENT,), b"<response><item/></response>"),
], ids=["batch", "registry", "damaged"])
def test_invalid_or_ambiguous_client_registry_prevents_all_candidate_effects(started, fresh):
    d = Debugger()
    d.prepare()
    d.responses[POLL].append(events(*started, stop=CLIENT))
    d.responses[REGISTRY].append(fresh)
    arrival = d.session.wait_for_stop(LaunchClient())
    assert isinstance(arrival.stop, Unknown)
    assert "clearBreakOnNextStatement" not in d.calls
    assert LINK not in d.calls
    assert d.calls.count("setBreakpoints") == 1


def test_client_before_authentication_allows_only_own_cleanup():
    d = Debugger()
    client = d.launch()
    assert d.session.terminate_bound_session(client).presence is Presence.UNVERIFIED
    assert isinstance(d.session.continue_until_stop(client, BoundServer(client)).step, NotSent)
    assert KILL not in d.calls and "step" not in d.calls
    assert d.session.disconnect().targets == ((client, Completed(Detached())),)


def test_ambiguous_servers_do_not_attach_or_continue():
    d = Debugger()
    client = d.launch()
    d.responses[REGISTRY].append(registry(CLIENT, SERVER, identity(8, "Server")))
    binding = d.session.bind_client(client)
    assert not isinstance(binding.registry, Completed)
    assert not binding.attachments
    assert isinstance(d.session.continue_until_stop(client, BoundServer(client)).step, NotSent)
    assert d.calls.count(LINK) == 1


def test_file_waits_for_related_emulation_and_leaves_exit_verification_to_process_owner():
    d = Debugger(server=False)
    assert isinstance(d.session.prepare((POINT,)).baseline, Skipped)
    d.responses[POLL].append(events(CLIENT, stop=CLIENT))
    client = d.session.wait_for_stop(LaunchClient()).stop.value.target
    d.responses[REGISTRY].append(registry(CLIENT))
    d.session.bind_client(client)
    d.responses[POLL].append(events(identity(8, "ServerEmulation", seance=8), FILE, stop=FILE))
    entry = d.session.continue_until_stop(client, BoundServer(client))
    assert entry.stop.target == entry.attachments[0].target
    assert d.session.terminate_bound_session(client).presence is Presence.UNVERIFIED
    assert KILL not in d.calls


def test_sparse_discovery_cannot_redirect_next_stop_to_another_instance():
    d = Debugger()
    client, server = d.bind()
    d.responses[POLL].extend([events(stop=SERVER), events(stop=SERVER)])
    d.session.continue_until_stop(client, BoundServer(client))
    d.session.continue_until_stop(server, Exact(server))
    d.session.finish_opening()
    sparse = SERVER.replace(f"<infoBaseInstanceID>{UUID(int=77)}</infoBaseInstanceID>", "")
    d.responses[POLL].extend([events(sparse), events(stop=identity(3, "Server", instance=99))])
    result = d.session.continue_until_stop(server, Exact(server))
    assert result.end is End.LOST
    assert result.stop is None


def test_partial_ui_registration_is_released_even_when_baseline_fails():
    d = Debugger()
    d.responses[REGISTRY].append(b"<broken/>")
    prep = d.session.prepare((POINT,))
    assert isinstance(prep.ui, Completed)
    assert isinstance(prep.baseline, Unknown)
    assert isinstance(prep.settings, Skipped)
    assert d.session.disconnect().ui == Completed(Detached())


def test_unconfirmed_points_after_link_preserve_link_for_cleanup():
    d = Debugger()
    d.prepare()
    d.responses[REGISTRY].append(registry(CLIENT))
    d.responses[POLL].append(events(CLIENT))
    d.responses["setBreakpoints"].append(None)
    arrival = d.session.wait_for_stop(LaunchClient())
    assert isinstance(arrival.stop, Unknown)
    attachment, = arrival.attachments
    assert isinstance(attachment.link, Completed)
    assert isinstance(attachment.points, Unknown)
    assert d.session.disconnect().targets == ((attachment.target, Completed(Detached())),)


def test_deadline_during_empty_polls_preserves_cleanup_and_prohibits_new_step():
    d = Debugger()
    client, server = d.bind()
    d.now = 97
    waiting = d.session.continue_until_stop(client, BoundServer(client))
    assert waiting.end == End.OPENING_TIMEOUT
    assert isinstance(waiting.step, Completed)
    assert isinstance(d.session.continue_until_stop(server, Exact(server)).step, NotSent)
    assert d.calls.count("step") == 1
    assert len(d.session.disconnect().targets) == 2


def test_termination_uses_fresh_full_identity_and_observation_never_resends():
    d = Debugger()
    client, server = d.bind()
    foreign = identity(8, "Server", instance=21)
    d.responses[REGISTRY].extend([
        registry(CLIENT, SERVER, foreign), registry(CLIENT, foreign),
        b"<response><item/></response>", registry(foreign),
    ])
    d.responses[KILL].extend([b"", None])
    termination = d.session.terminate_bound_session(server)
    assert [target for target, _ in termination.requests] == [server, client]
    assert isinstance(termination.requests[1][1], Unknown)
    assert termination.presence is Presence.UNVERIFIED
    assert d.session.observe_termination(server).presence is Presence.ABSENT
    assert d.calls.count(KILL) == 2
    assert str(UUID(int=3)).encode() in d.bodies[KILL][0]
    assert str(UUID(int=1)).encode() in d.bodies[KILL][1]
    assert all(str(UUID(int=42)).encode() in body for body in d.bodies[KILL])


def test_partial_identity_cannot_prove_absence_or_authorize_termination():
    d = Debugger()
    client, server = d.bind()
    partial = CLIENT.replace(f"<seanceId>{UUID(int=42)}</seanceId>", "")
    d.responses[REGISTRY].extend([registry(partial), registry(partial)])
    assert d.session.terminate_bound_session(client).presence is Presence.UNVERIFIED
    assert d.session.observe_termination(server).presence is Presence.UNVERIFIED
    assert KILL not in d.calls


def test_unknown_attachment_and_unknown_ui_remain_owned_for_cleanup():
    d = Debugger()
    d.prepare()
    d.responses[POLL].append(events(CLIENT))
    d.responses[REGISTRY].append(registry(CLIENT))
    d.responses[LINK].extend([None, b""])
    d.responses["detachDebugUI"].extend([None, b""])
    arrival = d.session.wait_for_stop(LaunchClient())
    assert isinstance(arrival.attachments[0].link, Unknown)
    first = d.session.disconnect()
    assert first.targets == ((arrival.attachments[0].target, Completed(Detached())),)
    assert isinstance(first.ui, Unknown)
    second = d.session.disconnect()
    assert not second.targets and isinstance(second.ui, Completed)


def test_opening_deadline_is_released_only_at_handoff():
    d = Debugger()
    client, server = d.bind()
    d.responses[POLL].extend([events(stop=SERVER), events(stop=SERVER), events(stop=SERVER)])
    d.session.continue_until_stop(client, BoundServer(client))
    d.session.continue_until_stop(server, Exact(server))
    d.session.finish_opening()
    d.now = 200
    assert d.session.continue_until_stop(server, Exact(server)).end is End.STOPPED


def test_timeout_between_preparation_steps_preserves_confirmed_ui():
    d = Debugger()
    d.now = 99
    prep = d.session.prepare((POINT,))
    assert isinstance(prep.ui, Completed)
    assert prep.baseline.reason.kind == "opening_timeout"
    assert isinstance(prep.settings, Skipped)
    assert d.session.disconnect().ui == Completed(Detached())


def test_verification_ping_defers_immediate_maintenance():
    d = Debugger()
    d.prepare()
    assert d.session.maintain(5.0) is None
    assert d.calls.count(POLL) == 1


def test_registry_can_lag_a_partial_target_notice():
    d = Debugger()
    d.prepare()
    notice = CLIENT.replace(f"<infoBaseInstanceID>{UUID(int=77)}</infoBaseInstanceID>", "")
    d.responses[POLL].extend([events(notice), events(stop=CLIENT)])
    d.responses[REGISTRY].extend([registry(), registry(CLIENT)])
    arrival = d.session.wait_for_stop(LaunchClient())
    assert isinstance(arrival.stop, Completed)
    assert d.calls.count(LINK) == 1


def test_missing_server_session_details_prevent_opening():
    d = Debugger()
    d.prepare()
    incomplete = CLIENT.replace(f"<seanceId>{UUID(int=42)}</seanceId>", "")
    d.responses[POLL].append(events(incomplete, stop=incomplete))
    d.responses[REGISTRY].append(registry(incomplete))
    arrival = d.session.wait_for_stop(LaunchClient())
    assert isinstance(arrival.stop, Unknown)
    assert LINK not in d.calls


def test_ended_arrival_is_never_attached():
    d = Debugger()
    d.prepare()
    ended = f"<result><cmdID>targetEnded</cmdID>{CLIENT}</result></response>".encode()
    d.responses[POLL].append(events(CLIENT, stop=CLIENT).replace(b"</response>", ended))
    d.responses[REGISTRY].append(registry(CLIENT))
    arrival = d.session.wait_for_stop(LaunchClient())
    assert isinstance(arrival.stop, Unknown)
    assert LINK not in d.calls
    assert len(arrival.observations) == 3


@pytest.mark.parametrize("token, interrupted", [("owned", False), ("other", False), ("owned", True)])
def test_only_the_verified_launch_can_bind(rig, token, interrupted):
    from onec_runtime.application.execution.opening import OpeningFailure, verify_and_bind
    from onec_runtime.application.debugger.models import Binding, Gap

    d = Debugger()
    d.prepare()
    d.responses[POLL].append(events(CLIENT, stop=CLIENT))
    d.responses[REGISTRY].extend([registry(CLIENT), registry(CLIENT, SERVER)])
    arrival = d.session.wait_for_stop(LaunchClient())

    def answer(peer):
        data = ElementTree.fromstring(peer.bodies["evalExpr"][0])
        key = data.findtext(".//{*}expressionResultID")
        return rig.value(event=True, text=token, key=key)

    d.responses["evalExpr"].append(b"<response/>")
    if interrupted:
        d.responses[POLL].append(None)
    d.responses[POLL].append(answer)
    binding = verify_and_bind(d.session, d.session, arrival, "owned")
    assert d.calls.count("evalExpr") == 1
    if token == "owned" and not interrupted:
        assert isinstance(binding, Binding)
        assert d.calls.count(LINK) == 2
    else:
        assert isinstance(binding, OpeningFailure)
        assert d.calls.count(LINK) == 1
        assert d.calls.count("setAutoAttachSettings") == 1
        if interrupted:
            assert Gap() in binding.observations
    assert "step" not in d.calls and KILL not in d.calls


def test_incomplete_server_registry_is_not_control_authority():
    d = Debugger()
    client, _ = d.bind()
    partial = SERVER.replace(f"<infoBaseInstanceID>{UUID(int=77)}</infoBaseInstanceID>", "")
    d.responses[REGISTRY].extend([registry(partial), registry(partial)])
    assert d.session.terminate_bound_session(client).presence is Presence.UNVERIFIED
    assert d.session.observe_termination(client).presence is Presence.UNVERIFIED
    assert KILL not in d.calls


def test_conflicting_session_number_blocks_termination():
    d = Debugger()
    client = d.launch()
    known = SERVER.replace("</targetID>", "<seanceNo>4</seanceNo></targetID>")
    d.responses[REGISTRY].append(registry(CLIENT, known))
    d.session.bind_client(client)
    replacement = known.replace("<seanceNo>4", "<seanceNo>5")
    d.responses[REGISTRY].append(registry(replacement))
    assert d.session.terminate_bound_session(client).presence is Presence.UNVERIFIED
    assert KILL not in d.calls
