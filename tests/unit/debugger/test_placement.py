"""Exercise ownership across two real bound services, including local operations."""
from uuid import uuid4

import pytest

from onec_runtime.application.execution.worker_binding import Placement
from onec_runtime.application.execution.worker_points import BreakpointWorkspace
from onec_runtime.domain.execution.frames import AccessDenied, FrameBindings
from onec_runtime.infrastructure.rdbg.maintenance import Maintenance

from .conftest import Peer
from test_worker_service import placement


def bound(rig):
    frames = FrameBindings()
    frames.open_service(rig.frame.target, (0,), 0)
    points = BreakpointWorkspace((rig.location,))
    binding = placement(Placement(frames, points))
    return frames, Maintenance(rig.session, interval_s=5), binding, points


def test_cross_session_local_paths_and_expiration(rig):
    state, owner, binding, _ = bound(rig)
    state_b, owner_b, binding_b, _ = bound(Peer())
    with owner.command(uuid4(), state) as access, owner_b.command(uuid4(), state_b) as other:
        worker = binding.for_command(access)
        assert worker.publish_methods(()).status == "unchanged"
        assert worker.snapshot().generation is None
        with pytest.raises(AccessDenied):
            binding.for_command(other)
        with pytest.raises(AccessDenied):
            binding_b.for_command(access)
    with pytest.raises(AccessDenied):
        worker.snapshot()
    assert not rig.calls


def test_unrelated_capture_rejected_before_access(rig):
    state, owner, binding, _ = bound(rig)
    state.start_main(17)
    with pytest.raises(AccessDenied):
        state.open_capture(rig.other_ref, (0, 2), 0, 2, main_id=17)
    with pytest.raises(AccessDenied):
        state.open_capture(rig.frame.target, (0, 2), 0, 2, main_id=18)
    assert not rig.calls


def test_borrowed_evaluation_cannot_follow_the_next_command(rig):
    from onec_runtime.application.debugger.models import EvalOptions, NotSent

    state, owner, _, workspace = bound(rig)
    placement_owner = Placement(state, workspace)
    with owner.command(uuid4(), state) as access:
        command = placement_owner.resolve(access)
        assert not hasattr(command, "frame")
        assert not hasattr(command, "debugger")
        evaluate = command.evaluate_service
    with owner.command(uuid4(), state):
        assert isinstance(evaluate("Expired()", EvalOptions()), NotSent)
    assert not rig.calls
