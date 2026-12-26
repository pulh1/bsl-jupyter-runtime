"""Lifetime and physical address checks under actual command admission."""
from threading import Event, Thread
from uuid import uuid4
from xml.etree.ElementTree import fromstring

import pytest

from onec_runtime.application.debugger.models import (
    Completed, NotSent, Unknown, ValuePath,
)
from onec_runtime.application.execution.access import SessionBusy, AccessDenied
from onec_runtime.application.execution.opening import FileLaunch
from onec_runtime.domain.execution.frames import FrameBindings, FrameRef
from onec_runtime.infrastructure.rdbg.maintenance import Maintenance


def startup(rig):
    state = FrameBindings()
    ref = state.open_service(rig.frame.target, (0,), 0)
    return state, ref, Maintenance(rig.session, interval_s=10)


def test_close_wakes_after_exclusive_verification(rig, monkeypatch):
    _, _, owner = startup(rig)
    waiting = Event()
    wait = owner._guard.wait

    def mark_wait(timeout=None):
        waiting.set()
        return wait(timeout)

    monkeypatch.setattr(owner._guard, "wait", mark_wait)
    results = []
    closer = Thread(target=lambda: results.append(owner.close()), daemon=True)
    with owner.control():
        closer.start()
        assert waiting.wait(3)
        assert not results
    closer.join(2)
    assert len(results) == 1


def test_access_expires_and_late_stop_cannot_interrupt_next(rig):
    state, _, owner = startup(rig)
    old = uuid4()
    with owner.command(old, state) as previous:
        with pytest.raises(SessionBusy):
            with owner.command(uuid4(), state):
                pass
        assert not owner.try_maintain()
    with owner.command(uuid4(), state) as current:
        assert not owner.request_stop(old)
        assert isinstance(previous.read_locals(FrameRef(state.current, 0)).result, NotSent)
        rig.respond(lambda: rig.value())
        assert isinstance(current.evaluate_service("1").result, Completed)
    assert rig.calls == ["evalExpr"]


def test_exact_frames_and_old_stop(rig):
    state, original, owner = startup(rig)
    state.start_main(17)
    ref = state.open_capture(rig.frame.target, (0, 1, 2), 0, 2, main_id=17)
    with owner.command(uuid4(), state) as access:
        assert isinstance(access.read_locals(FrameRef(original, 0)).result, NotSent)
        assert isinstance(access.read_value(FrameRef(ref, 3), ValuePath("X")).result, NotSent)
        assert not rig.calls
        rig.respond(lambda: rig.value(variables=True), rig.value, rig.value)
        access.read_locals(FrameRef(ref, 1))
        access.read_value(FrameRef(ref, 1), ValuePath("Items", (3, "Amount")))
        access.evaluate_service("Export()")
        xml = [fromstring(p) for p in rig.payloads]
        assert [doc.findtext(".//{*}stackLevel") for doc in xml] == ["1", "1", "2"]
        assert xml[1].findtext(".//{*}expression") == "Items[3].Amount"


@pytest.mark.parametrize("origin,viewed", [(0, 1), (1, 0)])
def test_writeback_uses_capture_origin_even_when_viewing_another_frame(rig, monkeypatch, origin, viewed):
    state, _, owner = startup(rig)
    state.start_main(17)
    ref = state.open_capture(rig.frame.target, (0, 1, 2), origin, 2, main_id=17)
    recorded = []
    modify = rig.session.modify_value

    def record_write(frame, path, expression):
        recorded.append((frame.target, frame.level, path, expression))
        return modify(frame, path, expression)

    monkeypatch.setattr(rig.session, "modify_value", record_write)
    rig.respond(rig.value, rig.loss)
    with owner.command(uuid4(), state) as access:
        access.read_value(FrameRef(ref, viewed), ValuePath("Сумма"))
        result = access.write_capture_root("Сумма", "300").result
        assert recorded == [(rig.frame.target, origin, ValuePath("Сумма"), "300")]
        if origin:
            assert isinstance(result, NotSent)
            assert result.reason.kind == "not_sent"
            assert rig.calls == ["evalExpr"]
        else:
            assert isinstance(result, Unknown)
            assert rig.calls == ["evalExpr", "modifyValue"]
            assert isinstance(access.continue_until_stop().step, NotSent)


def test_inspection_rejects_expressions_and_write_needs_capture(rig):
    state, ref, owner = startup(rig)
    with owner.command(uuid4(), state) as access:
        for path in (ValuePath("Work()"), ValuePath("X", ("Y()",)), ValuePath("X", (True,))):
            assert isinstance(access.read_value(FrameRef(ref, 0), path).result, NotSent)
        assert isinstance(access.write_capture_root("X", "42").result, NotSent)
        for name in ("state", "resolve", "service_frame", "origin_frame", "evaluate",
                     "modify_value", "set_breakpoints", "revoke", "terminate_interrupted_work"):
            assert not hasattr(access, name)
    assert not rig.calls


def test_simultaneous_stop_preserves_export_but_blocks_write_and_continue(rig):
    state, _, owner = startup(rig)
    state.start_main(17)
    state.open_capture(rig.frame.target, (0, 2), 0, 2, main_id=17)
    rig.respond(b"<response/>", lambda: rig.batch(rig.stop(), rig.value(event=True, text="key")))
    with owner.command(uuid4(), state) as access:
        result = access.evaluate_service("Export()").result
        assert result.value.value.presentation == "key"
        assert isinstance(access.write_capture_root("X", "Fetch()").result, NotSent)
        assert isinstance(access.continue_until_stop().step, NotSent)
    assert rig.calls == ["evalExpr", "pingDebugUIParams"]


def test_idle_event_invalidates_stop_before_first_effect(rig):
    state, _, owner = startup(rig)
    rig.respond(rig.stop)
    assert owner.try_maintain()
    assert state.current is not None
    with pytest.raises(AccessDenied):
        with owner.command(uuid4(), state):
            pytest.fail("stale access granted")
    assert state.current is None
    assert rig.calls == ["pingDebugUIParams"]


def test_stop_while_waiting_keeps_confirmation_and_denies_next_call(rig):
    state, _, owner = startup(rig)
    started, release = Event(), Event()
    execution_id = uuid4()
    results = []

    def blocked():
        started.set()
        assert release.wait(5)
        return rig.value()

    def run():
        with owner.command(execution_id, state) as access:
            results.append(access.evaluate_service("1").result)
            results.append(access.evaluate_service("2").result)

    rig.respond(blocked)
    thread = Thread(target=run)
    thread.start()
    try:
        assert started.wait(5)
        assert owner.request_stop(execution_id)
        assert not owner.try_maintain()
    finally:
        release.set()
        thread.join(5)
    assert [type(result) for result in results] == [Completed, NotSent]
    assert rig.calls == ["evalExpr"]


def test_stop_before_first_exchange(rig):
    state, _, owner = startup(rig)
    execution_id = uuid4()
    with owner.command(execution_id, state) as access:
        assert owner.request_stop(execution_id)
        assert isinstance(access.evaluate_service("1").result, NotSent)
    assert not rig.calls


def test_lost_result_keeps_ordinary_access_closed(rig):
    state, _, owner = startup(rig)
    rig.respond(rig.loss, lambda: rig.advance(30))
    with owner.command(uuid4(), state) as access:
        assert isinstance(access.evaluate_service("1").result, Unknown)
    with pytest.raises(AccessDenied):
        with owner.command(uuid4(), state):
            pytest.fail("admitted with possible unfinished work")


def test_valid_continue_closes_original_frame(rig):
    state, ref, owner = startup(rig)
    rig.respond(b"", rig.stop)
    with owner.command(uuid4(), state) as access:
        outcome = access.continue_until_stop()
        assert outcome.stop is not None
        assert state.current is None
        assert isinstance(access.read_locals(FrameRef(ref, 0)).result, NotSent)
    assert state.open_service(rig.frame.target, (0,), 0) != ref


def test_idle_tick_and_command_handoff_retain_observations(rig):
    state, _, owner = startup(rig)
    started, release = Event(), Event()
    attempted = Event()
    failures = []

    def packet():
        started.set()
        assert release.wait(5)
        return rig.stop()

    def command():
        attempted.set()
        try:
            with owner.command(uuid4(), state):
                failures.append("entered")
        except AccessDenied:
            failures.append("stale")

    rig.respond(packet)
    tick, contender = Thread(target=owner.try_maintain), Thread(target=command)
    tick.start()
    assert started.wait(5)
    contender.start()
    assert attempted.wait(5)
    release.set()
    tick.join(5)
    contender.join(5)
    assert failures == ["stale"]
    assert rig.calls == ["pingDebugUIParams"]


def test_stop_during_pending_evaluation_requests_file_exit_once(rig):
    state = FrameBindings()
    state.open_service(rig.frame.target, (0,), 0)
    state.start_main(17)
    state.open_capture(rig.frame.target, (0, 2), 0, 2, main_id=17)
    exits = []

    class Process:
        def terminate_and_confirm(self):
            exits.append("requested")
            return False

    launch = FileLaunch(Process)
    launch.start()
    owner = Maintenance(rig.session, interval_s=10, terminate=launch.terminate)
    execution = uuid4()

    def dispatch():
        assert owner.request_stop(execution)
        return b"<response/>"

    rig.respond(dispatch)
    with owner.command(execution, state) as access:
        assert isinstance(access.evaluate_service("work()").result, Unknown)
        assert not exits
    assert exits == ["requested"]
    assert owner.termination.presence.value == "unverified"
    assert not owner.request_stop(execution)
    assert rig.calls == ["evalExpr"]


def test_completed_result_following_stop_does_not_terminate_file(rig):
    state, _, owner = startup(rig)
    execution = uuid4()

    def dispatch():
        assert owner.request_stop(execution)
        return rig.value()

    rig.respond(dispatch)
    with owner.command(execution, state) as access:
        assert isinstance(access.evaluate_service("1").result, Completed)
    assert owner.termination is None


def test_unrelated_idle_observation_does_not_disable_future_ticks(rig):
    state, _, owner = startup(rig)
    rig.respond(rig.stop(rig.other), b"")
    assert owner.try_maintain()
    assert not owner.try_maintain()
    rig.advance(11)
    assert owner.try_maintain()
    with owner.command(uuid4(), state) as access:
        assert len(access.observations) == 1
        assert access.observations[0].stop.target == rig.other_ref


def test_stop_with_unknown_write_cannot_leave_the_assignment_running(rig):
    state = FrameBindings()
    state.open_service(rig.frame.target, (0,), 0)
    state.start_main(17)
    state.open_capture(rig.frame.target, (0, 2), 0, 2, main_id=17)
    exits = []

    class Process:
        def terminate_and_confirm(self):
            exits.append(True)
            return True

    launch = FileLaunch(Process)
    launch.start()
    owner = Maintenance(rig.session, interval_s=10, terminate=launch.terminate)
    execution = uuid4()

    def interrupted_write():
        assert owner.request_stop(execution)
        raise TimeoutError

    rig.respond(interrupted_write)
    with owner.command(execution, state) as access:
        outcome = access.write_capture_root("A", "Work()")
        assert isinstance(outcome.result, Unknown)
    assert exits == [True]
    assert owner.termination.presence.value == "absent"
    assert rig.calls == ["modifyValue"]


@pytest.mark.parametrize("root", ["Область", "Region", "Stack"])
def test_preprocessor_names_are_readable_and_writable_capture_roots(rig, root):
    from .test_exchange import WRITE, ID

    state, _, owner = startup(rig)
    state.start_main(17)
    ref = state.open_capture(rig.frame.target, (0, 1), 0, 1, main_id=17)
    rig.respond(rig.value, lambda: WRITE.replace(str(ID).encode(), rig.key.encode()))
    with owner.command(uuid4(), state) as access:
        read = access.read_value(FrameRef(ref, 0), ValuePath(root))
        assert isinstance(read.result, Completed)
        write = access.write_capture_root(root, "1")
        assert isinstance(write.result, Completed)
    assert rig.calls == ["evalExpr", "modifyValue"]
    assert [fromstring(data).findtext(".//{*}expression") for data in rig.payloads] == [root, root]


def test_inspection_accepts_keywords_only_after_a_dot(rig):
    state, ref, owner = startup(rig)
    rig.respond(rig.value)
    with owner.command(uuid4(), state) as access:
        frame = FrameRef(ref, 0)
        for invalid in (ValuePath("По"), ValuePath("Item", ("По()",)), ValuePath("Item", ("По.X",))):
            assert isinstance(access.read_value(frame, invalid).result, NotSent)
        read = access.read_value(frame, ValuePath("Item", ("По", 0, "If")))
        assert isinstance(read.result, Completed)
    assert rig.calls == ["evalExpr"]
    assert fromstring(rig.payloads[0]).findtext(".//{*}expression") == "Item.По[0].If"
