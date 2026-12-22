from dataclasses import replace
from uuid import uuid4

import pytest

from onec_runtime.application.worker.ports import Evidence
from onec_runtime.domain.worker.catalog import CatalogError
from test_worker_publication import environment


@pytest.mark.parametrize("action", ["stage_batch", "prepare_root", "points", "swap_root"])
def test_late_confirmation_without_replay(action):
    catalog, target, points, publisher, run = environment()
    target.lost.add(action)
    unresolved = run()
    assert unresolved.status == "unknown" and unresolved.snapshot is None
    with pytest.raises(CatalogError):
        catalog.snapshot()
    assert run().status == "rejected"
    evidence = (Evidence(action, unresolved.attempt_id, target.target_id, "confirmed")
                if action == "points" else target.late)
    for wrong in (replace(evidence, target_id=uuid4()), replace(evidence, attempt_id=uuid4()),
                  replace(evidence, action="release_root"), replace(evidence, index=90)):
        assert publisher.reconcile(unresolved.attempt_id, wrong).status == "unknown"
    if action == "swap_root":
        for change in (dict(manifest_id="other"), dict(previous_root="wrong"), dict(generation=9)):
            foreign = replace(evidence.facts, plan=replace(evidence.facts.plan, **change))
            assert publisher.reconcile(unresolved.attempt_id, replace(evidence, facts=foreign)).status == "unknown"
    result = publisher.reconcile(unresolved.attempt_id, evidence)
    assert result.status == "confirmed"
    assert target.events.count(action) == 1
    assert points.observed == ([("points", "confirmed")] if action == "points" else [])
    assert target.active.key == catalog.snapshot().generation.root_key


def test_workspace_commit_lost_after_swap():
    catalog, target, _, publisher, run = environment()
    target.reject.add("commit_points")
    pending = run()
    assert pending.status == "points_pending"
    assert catalog.status().confirmed_root == target.active.key
    with pytest.raises(CatalogError):
        catalog.snapshot()
    target.reject.clear()
    assert publisher.reconcile(pending.attempt_id).status == "confirmed"
    assert target.events.count("swap_root") == 1


@pytest.mark.parametrize("action", ["restore", "discard_root"])
def test_cleanup_unknown(action):
    catalog, target, points, publisher, run = environment()
    target.reject.add("swap_root")
    target.lost.add(action)
    pending = run()
    assert pending.status == "unknown"
    late = (target.late if action == "discard_root" else
            Evidence(action, pending.attempt_id, target.target_id, "confirmed"))
    assert publisher.reconcile(pending.attempt_id, late).status == "rejected"
    assert catalog.snapshot().generation is None and not target.prepared
    assert points.observed == ([("restore", "confirmed")] if action == "restore" else [])
    assert target.events.count(action) == 1


def test_proven_cleanup_debt_retries_only_restore():
    catalog, target, _, publisher, run = environment()
    target.reject.update(("restore", "swap_root"))
    pending = run()
    assert pending.diagnostic == "cleanup_due"
    target.reject.clear()
    assert publisher.reconcile(pending.attempt_id).status == "rejected"
    assert target.events.count("restore") == 2
    assert target.events.count("swap_root") == 1
    assert not target.prepared
    assert catalog.snapshot().generation is None
