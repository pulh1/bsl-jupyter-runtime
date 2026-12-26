"""Continuation outcomes are independent of the step acknowledgement."""
import pytest

from onec_runtime.application.debugger.models import (
    Completed, End, Gap, Lost, NotSent, Stopped, Unknown,
)


def test_lost_step_can_still_reach_a_new_stop(rig):
    rig.respond(rig.loss, lambda: rig.advance(100), rig.stop)
    resumed = rig.resume()
    assert isinstance(resumed.step, Unknown)
    assert resumed.end is End.STOPPED
    assert [frame.address.level for frame in resumed.stop.frames] == [0, 2]
    assert not resumed.observations
    assert rig.calls.count("step") == 1


def test_lost_stop_packet_cannot_restore_the_old_frame(rig):
    rig.respond(b"", rig.loss)
    resumed = rig.resume()
    assert isinstance(resumed.step, Completed)
    assert resumed.end is End.LOST and resumed.stop is None
    assert resumed.observations == (Gap(),)


@pytest.mark.parametrize("reverse", [True, False])
def test_loss_dominates_expected_stop(rig, reverse):
    events = [rig.stop(), rig.ended()]
    rig.respond(b"", rig.batch(*(events[::-1] if reverse else events)))
    outcome = rig.resume()
    assert outcome.end is End.LOST
    assert outcome.stop is None
    assert {type(event) for event in outcome.observations} == {Lost, Stopped}


def test_unrelated_target_does_not_redirect_continue(rig):
    rig.respond(b"", rig.batch(rig.ended(rig.other), rig.stop()))
    outcome = rig.resume()
    assert outcome.end is End.STOPPED
    assert outcome.stop.target == rig.frame.target
    assert outcome.observations == (Lost(rig.other_ref),)


def test_addressed_interrupt_before_and_after_step(rig):
    rig.respond(b"", rig.interrupt)
    first = rig.resume()
    assert first.end is End.INTERRUPTED
    assert isinstance(first.step, Completed)
    assert isinstance(rig.resume().step, NotSent)
    assert rig.calls.count("step") == 1


def test_normal_continue_cannot_wait_for_an_unrelated_target(rig):
    rig.respond(b"", lambda: rig.stop(rig.other), rig.stop)
    result = rig.session.continue_until_stop(rig.frame.target)
    assert result.stop.target == rig.frame.target
    assert result.observations[0].stop.target == rig.other_ref
    assert rig.calls.count("step") == 1
