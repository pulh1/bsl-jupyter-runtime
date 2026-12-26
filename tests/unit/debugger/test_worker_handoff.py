"""Publication through a real debugger and service frame, with only the HTTP peer simulated."""
from uuid import uuid4
from xml.etree.ElementTree import fromstring

import pytest

from onec_runtime.application.debugger.models import Exact, NotSent
from onec_runtime.domain.execution.frames import AccessDenied
from worker_cell_cases import cell
from worker_target_cases import RootPeer, instruction
from test_worker_service import METHOD
from .test_placement import bound


def publication(rig, peer, *, level=0, stop_after=None, lost_swap=False):
    def respond():
        packet = fromstring(rig.payloads[-1])
        assert int(packet.findtext(".//{*}stackLevel")) == level
        code = instruction(packet.findtext(".//{*}expression"))
        raw = peer(code)
        if lost_swap and "|swap_root|" in raw:
            return rig.value(error=True)
        if stop_after and stop_after in raw:
            rig.script.appendleft(rig.batch(rig.value(event=True, text=raw), rig.stop()))
            return b"<response/>"
        return rig.value(text=raw)
    rig.respond(respond, respond, respond)
    return respond


def test_main_keeps_g1_across_g2_publication_and_releases_it_once(rig):
    state, owner, binding, _ = bound(rig)
    peer = RootPeer()
    release = publication(rig, peer)
    with owner.command(uuid4(), state) as access:
        worker = binding.for_command(access)
        first = worker.publish_methods(cell(METHOD, "A", 1))
        pin = worker.retain(first.snapshot)
        state.start_main(17)
        rig.respond(b"", rig.stop)
        arrival = access.continue_until_stop(rig.frame.target, Exact(rig.frame.target))
    levels = tuple(frame.address.level for frame in arrival.stop.frames)
    capture = state.open_capture(arrival.stop.target, levels, 0, 2, main_id=17)
    publication(rig, peer, level=2)
    with owner.command(uuid4(), state, expected=capture) as access:
        worker = binding.for_command(access)
        second = worker.publish_methods(cell(METHOD.replace("7", "42"), "A", 2))
        assert second.snapshot.generation.number == 2
        assert pin.snapshot.generation.number == 1
        assert pin.snapshot.generation.root_key in peer.retained

    with owner.command(uuid4(), state, expected=capture) as access:
        rig.respond(b"", rig.stop)
        capture_target = rig.frame.target
        resumed = access.continue_until_stop(capture_target, Exact(capture_target))
        assert resumed.stop.target == capture_target
    state.open_service(rig.frame.target, (0,), 0)
    with owner.command(uuid4(), state) as access:
        worker = binding.for_command(access)
        rig.respond(release)
        assert worker.release(pin).status == "confirmed"
        assert worker.snapshot().generation.number == 2
        assert not peer.retained
    assert rig.calls.count("step") == 2 and not rig.script


@pytest.mark.parametrize("action", ["prepare_root", "swap_root"])
def test_nested_result_and_simultaneous_loss_of_access(rig, action):
    state, owner, binding, _ = bound(rig)
    peer = RootPeer()
    publication(rig, peer, stop_after=f"|{action}|")
    with owner.command(uuid4(), state) as access:
        worker = binding.for_command(access)
        outcome = worker.publish_methods(cell(METHOD, "A", 1))
        assert state.current is None
        assert isinstance(access.evaluate(rig.frame, "unreachable").result, NotSent)
        with pytest.raises(AccessDenied):
            worker.snapshot()
    if action == "prepare_root":
        assert not peer.active and rig.calls.count("evalExpr") == 2
        assert outcome.diagnostic == "cleanup_due"
    else:
        assert outcome.status == "confirmed"
        assert peer.active["Generation"] == 1


def test_completed_evaluation_can_leave_active_root_unknown(rig):
    state, owner, binding, _ = bound(rig)
    peer = RootPeer()
    publication(rig, peer, lost_swap=True)
    with owner.command(uuid4(), state) as access:
        worker = binding.for_command(access)
        result = worker.publish_methods(cell(METHOD, "A", 1))
        assert result.status == "unknown" and peer.active
        assert worker.status().confirmed_root is None
        assert not access.unresolved
        assert worker.reconcile(result.attempt_id).status == "unknown"
    assert rig.calls == ["evalExpr"] * 3


def test_point_acknowledgement_loss_keeps_previous_set_and_candidate(rig):
    from onec_runtime.application.execution.worker_points import WorkerPoint

    state, owner, binding, points = bound(rig)
    peer = RootPeer()
    declarations = cell(METHOD, "A", 1)
    points.define((WorkerPoint(uuid4(), "worker", declarations[0].source.ref, 2),))
    publication(rig, peer)
    rig.script[2] = rig.loss
    with owner.command(uuid4(), state) as access:
        worker = binding.for_command(access)
        outcome = worker.publish_methods(declarations)
        assert outcome.status == "unknown" and outcome.diagnostic is None
        assert points.installed == (rig.location,)
        assert points.pending is not None
    assert not peer.active
    assert rig.calls == ["evalExpr", "evalExpr", "setBreakpoints"]


def test_point_revision_conflict_stops_at_map_change_without_sending(rig):
    from onec_runtime.application.execution.worker_points import WorkerPoint

    state, owner, binding, points = bound(rig)
    peer = RootPeer()
    declarations = cell(METHOD, "A", 1)
    points.define((WorkerPoint(uuid4(), "worker", declarations[0].source.ref, 2),))
    publication(rig, peer)
    rig.script.insert(2, b"")
    with owner.command(uuid4(), state) as access:
        worker = binding.for_command(access)
        first = worker.publish_methods(declarations)
        assert first.status == "confirmed"
        before = points.installed
        result = worker.publish_methods(cell("// new\n" + METHOD, "A", 2))
        assert result.status == "rejected" and result.diagnostic == "points_incompatible"
        assert worker.snapshot() is first.snapshot
        assert points.installed == before
        points.define(())
        rig.respond(b"")
        new = worker.publish_methods(cell("// new\n" + METHOD, "A", 2))
        assert new.status == "unchanged"
        assert new.snapshot.generation is first.snapshot.generation
    assert rig.calls.count("evalExpr") == 3
    assert rig.calls.count("setBreakpoints") == 2


def test_composition_uses_verified_loop_and_reuses_only_its_catalog(rig):
    from onec_runtime.application.debugger.models import Frame, Stop
    from onec_runtime.infrastructure.assembly import LiveBinding

    service = Stop(rig.frame.target, "service", (Frame(rig.frame, rig.location),))
    scope = LiveBinding(rig.session, service, (rig.location,), interval_s=300, service_level=0)
    peer = RootPeer()
    publication(rig, peer)
    try:
        with scope.command(uuid4()) as (access, first):
            assert first.publish_methods(cell(METHOD, "A", 1)).status == "confirmed"
        with scope.command(uuid4()) as (access, second):
            assert second.snapshot().generation.number == 1
            assert second.publish_methods(cell(METHOD, "A", 1)).status == "unchanged"
            with pytest.raises(AccessDenied):
                first.snapshot()
        assert rig.calls == ["evalExpr"] * 3
    finally:
        scope.close()
