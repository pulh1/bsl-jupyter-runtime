import pytest

from test_worker_publication import environment
from onec_runtime.domain.worker.catalog import CatalogError


class Owner:
    def resolve(self, access):
        access.require_valid()
        return access


@pytest.mark.parametrize("action", ["prepare_root", "points", "swap_root"])
def test_stop_preserves_preceding_effects(action):
    catalog, target, points, publisher, run = environment()
    target.blocked.add(action)
    result = run()
    assert target.sent and not target.active
    if action == "prepare_root":
        assert result.status == "not_sent"
        assert not target.prepared
        return
    assert target.prepared
    assert result.diagnostic == "cleanup_due"
    with pytest.raises(CatalogError):
        catalog.snapshot()
    assert "discard_root" not in target.events and "restore" not in target.events
    target.blocked.clear()
    settled = publisher.reconcile(result.attempt_id, target=target, points=points)
    assert settled.status == "not_sent"
    assert ("restore" in target.events) == (action == "swap_root")
    assert not target.prepared and not points.installed


def test_authorized_cleanup_uses_only_new_command_ports():
    from test_worker_service import Command, METHOD, placement
    from worker_cell_cases import cell
    from worker_target_cases import RootPeer

    peer = RootPeer()

    binding = placement(Owner())
    first = Command(peer)
    first.points.target.blocked.add("points")
    result = binding.for_command(first).publish_methods(cell(METHOD, "A", 1))
    first.active = False
    first.debugger.denied = True
    assert result.diagnostic == "cleanup_due" and len(peer.created) == 1
    fresh = Command(peer)
    settled = binding.for_command(fresh).reconcile(result.attempt_id)
    assert settled.status == "not_sent" and not peer.context
    assert fresh.debugger.calls == [fresh.frame]
    assert len(peer.sent) == 1 and len(peer.created) == 1


def test_last_release_retains_debt_until_new_command_and_cannot_repeat():
    from test_worker_release import generations

    catalog, target, points, releases, publish = generations()
    publish(1)
    pin = catalog.retain()
    publish(2)
    target.blocked.add("release_root")
    result = releases.release(pin, target=target, points=points)
    assert result.status == "not_sent" and catalog.status().releasing
    assert target.retained and target.events.count("release_root") == 0
    target.blocked.clear()
    assert releases.reconcile(result.operation_id, target=target, points=points).status == "confirmed"
    with pytest.raises(CatalogError):
        releases.reconcile(result.operation_id, target=target, points=points)
    assert not target.retained and target.events.count("release_root") == 1


@pytest.mark.parametrize("held", [False, True])
def test_rebind_resumes_only_local_commit_using_fresh_points(held):
    from test_worker_service import Command, METHOD, placement
    from worker_cell_cases import cell
    from worker_target import Points, Target
    from worker_target_cases import RootPeer

    peer = RootPeer()

    binding = placement(Owner())
    command = Command(peer)
    view = binding.for_command(command)
    first = view.publish_methods(cell(METHOD, "A", 1)).snapshot
    if held:
        pin = view.retain()
    command.points.target.reject.add("commit_points")
    shifted = cell("// moved\n" + METHOD, "A", 2)
    result = view.publish_methods(shifted)
    assert result.status == "points_pending"
    with pytest.raises(CatalogError):
        view.snapshot()
    command.active = False
    points = Points(Target())
    fresh = Command(peer, points)
    updated = binding.for_command(fresh).reconcile(result.attempt_id)
    assert updated.status == "unchanged"
    assert updated.snapshot.generation is first.generation
    assert updated.snapshot.bindings == shifted
    assert points.active == ((updated.snapshot, pin.snapshot) if held else (updated.snapshot,))
    assert points.target.events == ["commit_points"]
    assert not fresh.debugger.calls and len(peer.roots) == 1
