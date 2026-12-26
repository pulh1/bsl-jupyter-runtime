"""Exercise the real client and correlation through a scripted HTTP peer."""
import pytest

from onec_runtime.application.debugger.models import (
    Completed, EvalOptions, EvaluationError, Gap, NotSent, Page, Rejected,
    Unknown, ValuePath, Variables,
)


@pytest.mark.parametrize("deferred", [True, False])
def test_same_result_for_immediate_and_deferred(rig, deferred):
    if deferred:
        rig.respond(b"<response/>", b"", lambda: rig.value(event=True))
    else:
        rig.respond(lambda: rig.value())
    outcome = rig.session.evaluate(rig.frame, "1")
    assert outcome.result.value.value.value_decimal == "1"
    assert rig.calls.count("evalExpr") == 1
    assert rig.calls.count("pingDebugUIParams") == (2 if deferred else 0)


def test_collection_and_error(rig):
    rig.respond(lambda: rig.value(), lambda: rig.value(error=True))
    page = rig.session.evaluate(rig.frame, "Table", EvalOptions(start_index=0))
    assert isinstance(page.result.value, Page)
    failed = rig.session.evaluate(rig.frame, "1/0")
    assert isinstance(failed.result.value, EvaluationError)


def test_complete_empty_locals(rig):
    rig.respond(b"<response/>", lambda: rig.value(event=True, variables=True))
    assert rig.session.read_locals(rig.frame).result == Completed(Variables(()))
    assert rig.calls == ["evalLocalVariables", "pingDebugUIParams"]


def test_empty_polls_are_not_loss(rig):
    rig.respond(b"<response/>", lambda: rig.advance(50), lambda: rig.value(event=True))
    assert isinstance(rig.session.evaluate(rig.frame, "1").result, Completed)


@pytest.mark.parametrize("poll", [True, False])
def test_recovery_consumes_the_same_result(rig, poll):
    if poll:
        rig.respond(b"<response/>")
    rig.respond(rig.loss, b"", lambda: rig.value(event=True))
    outcome = rig.session.evaluate(rig.frame, "1")
    assert isinstance(outcome.result, Completed)
    assert outcome.observations == ((Gap(),) if poll else ())
    assert rig.calls.count("evalExpr") == 1


def test_expiry_has_one_deadline(rig):
    rig.respond(rig.loss, lambda: rig.advance(25), lambda: rig.advance(5))
    outcome = rig.session.evaluate(rig.frame, "1")
    assert isinstance(outcome.result, Unknown)
    assert rig.budgets[-1] == 5
    assert rig.calls.count("evalExpr") == 1


def test_assignment_loss_does_not_poll_or_retry(rig):
    rig.respond(rig.loss)
    outcome = rig.session.modify_value(rig.frame, ValuePath("A"), "1")
    assert isinstance(outcome.result, Unknown)
    assert rig.calls == ["modifyValue"]


def test_installation_outcomes(rig):
    assert isinstance(rig.session.set_breakpoints(()).result, NotSent)
    rig.respond(b"<response><result>rejected</result></response>", rig.loss)
    assert isinstance(rig.session.set_breakpoints((rig.location,)).result, Rejected)
    assert isinstance(rig.session.set_breakpoints((rig.location,)).result, Unknown)
    assert rig.calls == ["setBreakpoints"] * 2
