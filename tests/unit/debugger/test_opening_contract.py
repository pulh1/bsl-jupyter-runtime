"""Opening and shutdown through the debugger ports and a controlled HTTP peer."""
from uuid import UUID
from xml.etree.ElementTree import fromstring

import pytest

from onec_runtime.application.debugger.models import (
    Completed, End, Exact, NotSent, Presence, Rejected, Related, Stopped, Unknown,
)
from onec_runtime.application.execution.opening import (
    ExtensionContract, FileLaunch, Opening, OpeningFailure, ServerLaunch,
)
from onec_runtime.infrastructure.assembly import LiveBinding

from .test_exchange import ID, WRITE

from .test_lifecycle import (
    CLIENT, FILE, KILL, LINK, POINT, POLL, REGISTRY, SERVER, Debugger, events, identity, registry,
)


def sparse(target):
    return target.replace(f"<infoBaseInstanceID>{UUID(int=77)}</infoBaseInstanceID>", "")


def test_stop_survives_until_registry_confirms_client():
    d = Debugger()
    d.prepare()
    d.responses[POLL].extend([events(CLIENT, stop=CLIENT), events()])
    d.responses[REGISTRY].extend([registry(), registry(CLIENT)])
    arrival = d.session.wait_for_stop()
    assert isinstance(arrival.stop, Completed)
    assert arrival.stop.value.target == arrival.attachments[0].target
    assert not any(isinstance(item, Stopped) for item in arrival.observations)
    assert d.calls.count(LINK) == 1


def test_enrichment_of_related_target_preserves_ref_for_exact_continue():
    d = Debugger()
    client = d.launch()
    d.responses[REGISTRY].append(registry(CLIENT, sparse(SERVER)))
    d.responses[POLL].extend([events(stop=SERVER), events(stop=SERVER)])
    transition = d.session.continue_to_related(client, "Server")
    ref = transition.attachments[0].target
    assert transition.continuation.stop.target == ref
    service = d.session.continue_until_stop(ref)
    assert service.end == End.STOPPED and service.stop.target == ref
    assert d.calls.count("step") == 2


def test_related_target_inherits_the_verified_client_instance():
    d = Debugger(instance=None)
    client = d.launch()
    d.responses[REGISTRY].append(registry(CLIENT, sparse(SERVER)))
    wrong = SERVER.replace(str(UUID(int=77)), str(UUID(int=78)))
    d.responses[POLL].append(events(stop=wrong))
    transition = d.session.continue_to_related(client, "Server")
    assert transition.continuation.end == End.LOST
    assert transition.continuation.stop is None
    assert isinstance(d.session.continue_until_stop(transition.attachments[0].target).step, NotSent)
    assert d.calls.count("step") == 1


@pytest.mark.parametrize("early", [True, False])
def test_failed_points_preserve_attachment_and_actual_step(early):
    d = Debugger()
    d.prepare()
    d.responses[POLL].append(events(CLIENT, stop=CLIENT))
    d.responses[REGISTRY].append(registry(CLIENT))
    client = d.session.wait_for_stop().stop.value.target
    d.responses[REGISTRY].append(registry(CLIENT, SERVER) if early else registry(CLIENT))
    d.responses[POLL].append(events(SERVER, stop=SERVER))
    d.responses["setBreakpoints"].append(b"<response><result>rejected</result></response>")
    transition = d.session.continue_to_related(client, "Server")
    link, = transition.attachments
    assert isinstance(link.link, Completed)
    assert isinstance(link.points, Rejected)
    assert isinstance(transition.continuation.step, NotSent if early else Completed)
    assert transition.continuation.stop is None
    assert d.calls.count("step") == int(not early)
    assert len(d.session.disconnect().targets) == 2


class Process:
    def __init__(self):
        self.exits = 0

    def terminate_and_confirm(self):
        self.exits += 1
        return True


def opening_peer(rig, *, isolated=False, wrong_token=False, wrong_version=False):
    d = Debugger()
    related = FILE if isolated else SERVER
    process = Process()
    tokens = []
    launch = FileLaunch(lambda: process) if isolated else ServerLaunch(tokens.append)
    extension = ExtensionContract(POINT, POINT, POINT, "runtime", "2", "1")
    opening = Opening(launch, extension)
    if not isolated:
        d.responses[REGISTRY].extend([registry(), registry(CLIENT)])
    d.responses[REGISTRY].append(registry(CLIENT, related))
    d.responses[POLL].extend([b"", events(CLIENT, stop=CLIENT),
                              events(stop=related), events(stop=related)])
    seen = []

    def answer(peer):
        body = fromstring(peer.bodies["evalExpr"][-1])
        expression = body.findtext(".//{*}expression")
        key = body.findtext(".//{*}expressionResultID")
        if expression == "ПараметрЗапуска":
            assert tokens and tokens[0]
            return rig.value(text="foreign" if wrong_token else tokens[0], key=key)
        if expression == "ПродолжатьЦикл":
            value = "Истина" if "modifyValue" in peer.calls else "Ложь"
            return rig.value(text=value, key=key).replace("Строка".encode(), "Булево".encode())
        values = {
            "ИдентификаторПродуктаRuntime": "runtime",
            "ВерсияАртефактаRuntime": "2",
            "ВерсияПротоколаRuntime": "1",
        }
        value = values[expression]
        if wrong_version and expression in seen:
            value = "wrong"
        seen.append(expression)
        return rig.value(text=value, key=key)

    def write(peer):
        key = fromstring(peer.bodies["modifyValue"][-1]).findtext(".//{*}expressionResultID")
        return WRITE.replace(str(ID).encode(), key.encode())

    d.responses["evalExpr"].extend([answer] * 9)
    d.responses["modifyValue"].append(write)
    return d, opening, process


@pytest.mark.parametrize("isolated", [False, True])
def test_one_launch_owns_opening_and_termination(rig, isolated):
    d, opening, process = opening_peer(rig, isolated=isolated)
    binding = LiveBinding.open(d.session, opening, interval_s=300)
    assert isinstance(binding, LiveBinding), binding
    try:
        assert d.calls.count("step") == 2
        assert d.calls.count("evalExpr") == (8 if isolated else 9)
        if not isolated:
            d.responses[REGISTRY].extend([
                registry(CLIENT, SERVER, identity(7, "Server")), registry(CLIENT),
                registry(CLIENT), registry(), registry(),
            ])
        result = binding.terminate()
        assert result.presence is Presence.ABSENT
        calls = list(d.calls)
        assert binding.terminate() == result
        assert d.calls == calls
        assert process.exits == int(isolated)
        assert d.calls.count(KILL) == (0 if isolated else 3)
        if not isolated:
            assert str(UUID(int=1)).encode() in d.bodies[KILL][-1]
    finally:
        assert len(binding.close().targets) == 2


def test_failed_token_never_authorizes_a_step_or_termination(rig):
    d, opening, _ = opening_peer(rig, wrong_token=True)
    result = LiveBinding.open(d.session, opening, interval_s=300)
    assert isinstance(result, OpeningFailure)
    assert opening.launch.terminate(d.session).presence is Presence.UNVERIFIED
    assert d.calls.count(LINK) == 2 and "detachDebugUI" in d.calls
    assert KILL not in d.calls and "step" not in d.calls and "modifyValue" not in d.calls


@pytest.mark.parametrize("reuse_opening", [True, False])
def test_reusing_launch_cannot_close_the_first_binding(rig, reuse_opening):
    d, opening, process = opening_peer(rig, isolated=True)
    binding = LiveBinding.open(d.session, opening, interval_s=300)
    assert isinstance(binding, LiveBinding)
    try:
        again = opening if reuse_opening else Opening(opening.launch, opening.extension)
        other = Debugger()
        with pytest.raises(RuntimeError, match="already attempted"):
            LiveBinding.open(other.session, again, interval_s=300)
        assert process.exits == 0 and not other.calls
    finally:
        binding.terminate()
        binding.close()


def test_failed_entry_handshake_blocks_second_continue(rig):
    d, opening, _ = opening_peer(rig, wrong_version=True)
    assert isinstance(LiveBinding.open(d.session, opening, interval_s=300), OpeningFailure)
    assert d.calls.count("step") == 1
    assert d.calls.count(LINK) == 4 and "detachDebugUI" in d.calls


def test_lost_group_reply_allows_only_observation(rig):
    d, opening, _ = opening_peer(rig)
    binding = LiveBinding.open(d.session, opening, interval_s=300)
    assert isinstance(binding, LiveBinding)
    try:
        d.responses[REGISTRY].extend([registry(CLIENT, SERVER), registry(CLIENT),
                                      registry(CLIENT), registry()])
        d.responses[KILL].append(None)
        result = binding.terminate()
        assert isinstance(result.requests[0][1], Unknown)
        assert result.presence is Presence.PRESENT
        count = d.calls.count(REGISTRY)
        assert binding.terminate().presence is Presence.ABSENT
        assert d.calls.count(REGISTRY) == count + 1
        assert d.calls.count(KILL) == 1
    finally:
        binding.close()


@pytest.mark.parametrize("replacement", [identity(1, seance=333), identity(1, "Server")])
def test_contradictory_registry_blocks_transition_before_effects(replacement):
    d = Debugger()
    client = d.launch()
    d.responses[REGISTRY].append(registry(replacement, SERVER))
    result = d.session.continue_to_related(client, "Server")
    assert isinstance(result.continuation.step, NotSent)
    assert "step" not in d.calls and d.calls.count(LINK) == 1


def test_sparse_client_cannot_overwrite_configured_instance():
    d = Debugger()
    d.prepare()
    d.responses[REGISTRY].append(registry(sparse(CLIENT)))
    d.responses[POLL].extend([events(sparse(CLIENT)), events(stop=identity(1, instance=99))])
    assert isinstance(d.session.wait_for_stop().stop, Unknown)
    assert "step" not in d.calls


def test_seen_server_survives_lagging_transition_registry():
    d = Debugger()
    client = d.launch()
    d.responses[REGISTRY].append(registry(CLIENT))
    d.responses[POLL].append(events(stop=SERVER))
    transition = d.session.continue_to_related(client, "Server")
    assert transition.continuation.end is End.STOPPED
    assert transition.attachments[0].target == transition.continuation.stop.target


def test_changed_kind_cannot_prove_group_absent():
    d = Debugger()
    client, _ = d.bind()
    d.responses[REGISTRY].append(registry(identity(3, "ManagedClient")))
    result = d.session.observe_termination((Related(client, "Server"), Exact(client)))
    assert result.presence is Presence.UNVERIFIED


def test_group_verification_covers_every_termination_request():
    d = Debugger()
    client, _ = d.bind()
    d.responses[REGISTRY].extend([
        registry(SERVER, identity(7, "Server")), registry(identity(7, "Server", seance=99)),
    ])
    result = d.session.terminate(Related(client, "Server"))
    assert len(result.requests) == 2
    assert result.presence is Presence.UNVERIFIED


def test_registry_loss_before_dispatch_keeps_termination_available(rig):
    d, opening, _ = opening_peer(rig)
    binding = LiveBinding.open(d.session, opening, interval_s=300)
    try:
        d.responses[REGISTRY].extend([None, registry(CLIENT, SERVER)])
        assert not binding.terminate().requests
        d.responses[REGISTRY].extend([registry(CLIENT, SERVER), registry(CLIENT),
                                      registry(CLIENT), registry(), registry()])
        assert binding.terminate().presence is Presence.ABSENT
        assert d.calls.count(KILL) == 2
    finally:
        binding.close()


def test_failed_file_launch_cleans_up_process_and_both_links(rig):
    d, opening, process = opening_peer(rig, isolated=True, wrong_version=True)
    assert isinstance(LiveBinding.open(d.session, opening, interval_s=300), OpeningFailure)
    assert process.exits == 1
    assert d.calls.count(LINK) == 4 and "detachDebugUI" in d.calls
    assert KILL not in d.calls


def test_failed_launcher_releases_debugger_and_preserves_exception(rig):
    d, opening, _ = opening_peer(rig)

    def fail(token):
        raise RuntimeError("launcher failed")

    opening.launch = ServerLaunch(fail)
    with pytest.raises(RuntimeError, match="launcher failed"):
        LiveBinding.open(d.session, opening, interval_s=300)
    assert "detachDebugUI" in d.calls and KILL not in d.calls
    assert isinstance(opening.disconnection.ui, Completed)


def test_expired_registration_probe_does_not_start_process(rig):
    d, opening, _ = opening_peer(rig, isolated=True)

    def late(peer):
        peer.now = 101
        return b""

    d.responses[POLL][0] = late
    failed = LiveBinding.open(d.session, opening, interval_s=300)
    assert isinstance(failed, OpeningFailure)
    assert failed.reason.kind == "opening_timeout"
    assert isinstance(opening.preparation.check, Completed)
    assert opening.launch.process is None
    assert "detachDebugUI" in d.calls


def test_late_file_process_exit_is_observed_without_another_request():
    class SlowProcess(Process):
        def terminate_and_confirm(self):
            self.exits += 1
            return False

        def has_exited(self):
            return True

    process = SlowProcess()
    launch = FileLaunch(lambda: process)
    launch.start()
    control = Debugger().session
    assert launch.terminate(control).presence is Presence.UNVERIFIED
    assert launch.terminate(control).presence is Presence.ABSENT
    assert process.exits == 1


def test_instance_in_first_stop_constrains_related_even_with_sparse_registry():
    d = Debugger(instance=None)
    d.prepare()
    foreign = identity(3, "Server", instance=99)
    d.responses[POLL].extend([events(CLIENT, stop=CLIENT), events(stop=foreign)])
    d.responses[REGISTRY].extend([registry(sparse(CLIENT)), registry(sparse(CLIENT), foreign)])
    client = d.session.wait_for_stop().stop.value.target
    result = d.session.continue_to_related(client, "Server")
    assert result.continuation.stop is None
    assert d.calls.count(LINK) == 1


def test_verified_group_request_can_resume_after_lost_registry(rig):
    d, opening, _ = opening_peer(rig)
    binding = LiveBinding.open(d.session, opening, interval_s=300)
    try:
        d.responses[REGISTRY].extend([registry(CLIENT, SERVER), None, registry(CLIENT)])
        assert binding.terminate().presence is Presence.PRESENT
        assert d.calls.count(KILL) == 1
        d.responses[REGISTRY].extend([registry(CLIENT), registry(CLIENT), registry(), registry()])
        result = binding.terminate()
        assert result.presence is Presence.ABSENT and len(result.requests) == 2
        assert d.calls.count(KILL) == 2
        assert str(UUID(int=1)).encode() in d.bodies[KILL][-1]
    finally:
        binding.close()


def test_registry_conflicting_with_source_forbids_group_termination():
    d = Debugger()
    client, _ = d.bind()
    d.responses[REGISTRY].append(registry(identity(1, seance=88), SERVER))
    assert d.session.terminate(Related(client, "Server")).presence is Presence.UNVERIFIED
    assert KILL not in d.calls


def test_late_conflicting_stop_blocks_attachment_while_waiting_for_registry():
    d = Debugger()
    d.prepare()
    d.responses[POLL].extend([events(sparse(CLIENT)), events(stop=identity(1, instance=99))])
    d.responses[REGISTRY].extend([registry(), registry(sparse(CLIENT))])
    assert isinstance(d.session.wait_for_stop().stop, Unknown)
    assert LINK not in d.calls


def test_late_client_refinement_applies_without_client_in_transition_registry():
    d = Debugger(instance=None)
    d.prepare()
    foreign = identity(3, "Server", instance=99)
    d.responses[POLL].extend([events(sparse(CLIENT)), events(stop=CLIENT), events(stop=foreign)])
    d.responses[REGISTRY].extend([registry(sparse(CLIENT)), registry(foreign)])
    client = d.session.wait_for_stop().stop.value.target
    assert d.session.continue_to_related(client, "Server").continuation.stop is None
    assert d.calls.count(LINK) == 1


def open_sparse_pair():
    d = Debugger(instance=None)
    d.prepare()
    d.responses[REGISTRY].extend([registry(sparse(CLIENT)), registry(sparse(CLIENT), sparse(SERVER))])
    d.responses[POLL].extend([events(sparse(CLIENT), stop=sparse(CLIENT)), events(stop=sparse(SERVER))])
    client = d.session.wait_for_stop().stop.value.target
    server = d.session.continue_to_related(client, "Server").continuation.stop.target
    return d, client, server


@pytest.mark.parametrize("reverse", [True, False])
def test_fresh_client_instance_constrains_group_before_termination(reverse):
    d, client, _ = open_sparse_pair()
    records = [CLIENT, identity(3, "Server", instance=99)]
    d.responses[REGISTRY].extend([registry(*(reversed(records) if reverse else records)),
                                  registry(identity(3, "Server", instance=99))])
    group = Related(client, "Server")
    assert d.session.terminate(group).presence is Presence.UNVERIFIED
    assert KILL not in d.calls
    assert d.session.observe_termination((group, Exact(client))).presence is Presence.UNVERIFIED


@pytest.mark.parametrize("reverse", [True, False])
def test_contradictory_instance_refinements_in_exact_batch_block_stop(reverse):
    d, _, server = open_sparse_pair()
    records = [events(CLIENT), events(stop=identity(3, "Server", instance=99))]
    if reverse:
        records.reverse()
    d.responses[POLL].append(records[0].removesuffix(b"</response>") + records[1].removeprefix(b"<response>"))
    result = d.session.continue_until_stop(server)
    assert result.end is End.LOST and result.stop is None
    assert isinstance(d.session.continue_until_stop(server).step, NotSent)


@pytest.mark.parametrize("reverse", [True, False])
def test_bound_server_refines_instance_before_selecting_other_group_members(reverse):
    d, client, _ = open_sparse_pair()
    foreign = identity(7, "Server", instance=99)
    records = [sparse(CLIENT), SERVER, foreign]
    d.responses[REGISTRY].extend([registry(*(reversed(records) if reverse else records)), registry(foreign)])
    result = d.session.terminate(Related(client, "Server"))
    assert result.presence is Presence.ABSENT
    assert len(d.bodies[KILL]) == 1
    assert str(UUID(int=3)).encode() in d.bodies[KILL][0]
