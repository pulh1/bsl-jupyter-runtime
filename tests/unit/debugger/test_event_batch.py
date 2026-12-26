"""Tests of target, frame and event identities at the application boundary."""
from uuid import uuid4

from onec_runtime.application.debugger.models import (
    Completed, FrameAddress, Outcome, Variables, Unknown, Diagnostic,
)


def test_empty_variables_is_a_completed_read():
    read = Outcome(Completed(Variables(())))
    assert read != Outcome(Unknown(Diagnostic("lost")))
    assert FrameAddress(uuid4(), 2).level == 2


def test_foreign_and_previous_expression_ids_cannot_complete_next_call(rig):
    rig.respond(b"<response/>", lambda: rig.value(event=True, key=uuid4()), lambda: rig.value(event=True))
    first = rig.session.evaluate(rig.frame, "1")
    old = rig.key
    rig.respond(b"<response/>", lambda: rig.value(event=True, key=old), lambda: rig.value(event=True))
    second = rig.session.evaluate(rig.frame, "1")
    assert first == second
    assert isinstance(second.result, Completed)
    assert rig.calls == ["evalExpr", "pingDebugUIParams", "pingDebugUIParams"] * 2


def test_conflicting_results_of_same_call_have_no_winner(rig):
    rig.respond(b"<response/>", lambda: rig.batch(
        rig.value(event=True), rig.value(event=True, error=True),
    ))
    assert isinstance(rig.session.evaluate(rig.frame, "1").result, Unknown)
    assert rig.calls == ["evalExpr", "pingDebugUIParams"]


def test_event_order_preserves_result_and_unexpected_stop(rig):
    from onec_runtime.application.debugger.models import Stopped

    for before in (False, True):
        def response():
            packets = [rig.stop(), rig.value(event=True)]
            return rig.batch(*(packets if before else reversed(packets)))

        rig.respond(b"<response/>", response)
        outcome = rig.session.evaluate(rig.frame, "1")
        assert isinstance(outcome.result, Completed)
        assert len(outcome.observations) == 1
        assert isinstance(outcome.observations[0], Stopped)
    assert "step" not in rig.calls


def test_reused_remote_id_does_not_redirect_old_reference(rig):
    from onec_runtime.rdbg.models import DebugTarget, TargetId
    from onec_runtime.application.debugger.models import Lost, NotSent

    changed = DebugTarget(TargetId(rig.target, "another"), "Server", "Working")
    batch = rig.session._targets.ingest((changed,))
    assert Lost(rig.frame.target) in batch
    assert rig.session._targets.remember(changed) != rig.frame.target
    assert isinstance(rig.session.read_locals(rig.frame).result, NotSent)
    assert not rig.calls


def test_sparser_notice_cannot_erase_known_identity(rig):
    from onec_runtime.rdbg.models import DebugTarget, TargetId

    seance, instance = uuid4(), uuid4()
    known = TargetId(rig.target, "test", seance, 9, instance)
    partial = TargetId(rig.target, "test", seance)
    for address in (known, partial):
        ref = rig.session._targets.remember(DebugTarget(address, "Server", "Started"))
        assert ref == rig.frame.target
    assert rig.session._targets.address(ref) == known
