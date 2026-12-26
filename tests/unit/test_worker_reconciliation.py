import pytest

from onec_runtime.domain.worker.catalog import CatalogError
from test_worker_publication import environment


@pytest.mark.parametrize("action", ["stage_batch", "prepare_root", "points", "swap_root"])
def test_unknown_is_final_without_replay(action):
    catalog, target, points, publisher, run = environment()
    target.lost.add(action)
    unresolved = run()
    assert unresolved.status == "unknown" and unresolved.snapshot is None
    with pytest.raises(CatalogError):
        catalog.snapshot()
    assert run().status == "rejected"
    events = list(target.events)
    result = publisher.reconcile(unresolved.attempt_id, target=target, points=points)
    assert result.status == "unknown" and events == target.events


def test_workspace_commit_lost_after_swap():
    catalog, target, points, publisher, run = environment()
    target.reject.add("commit_points")
    pending = run()
    assert pending.status == "points_pending"
    assert catalog.status().confirmed_root == target.active.key
    with pytest.raises(CatalogError):
        catalog.snapshot()
    target.reject.clear()
    assert publisher.reconcile(pending.attempt_id, target=target, points=points).status == "confirmed"
    assert target.events.count("swap_root") == 1


@pytest.mark.parametrize("action", ["restore", "discard_root"])
def test_cleanup_unknown(action):
    catalog, target, points, publisher, run = environment()
    target.reject.add("swap_root")
    target.lost.add(action)
    pending = run()
    assert pending.status == "unknown"
    assert publisher.reconcile(pending.attempt_id, target=target, points=points).status == "unknown"
    with pytest.raises(CatalogError):
        catalog.snapshot()
    assert target.events.count(action) == 1


def test_proven_cleanup_debt_retries_only_restore():
    catalog, target, points, publisher, run = environment()
    target.reject.update(("restore", "swap_root"))
    pending = run()
    assert pending.diagnostic == "cleanup_due"
    target.reject.clear()
    assert publisher.reconcile(pending.attempt_id, target=target, points=points).status == "rejected"
    assert target.events.count("restore") == 2
    assert target.events.count("swap_root") == 1
    assert not target.prepared
    assert catalog.snapshot().generation is None
