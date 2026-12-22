from uuid import uuid4

import pytest

from onec_runtime.infrastructure.worker.target import TargetAdapter
from worker_cell_cases import cell
from worker_target_cases import RootPeer, candidate, prepare, stage


def notebook():
    return candidate(methods=cell("Процедура F() КонецПроцедуры", "A", 1))


@pytest.mark.parametrize("field", range(9))
def test_wrong_receipt(field):
    peer = RootPeer()
    target = TargetAdapter(uuid4(), peer)
    prepared = prepare(target, notebook())
    peer.lose = True
    result = target.swap_root(prepared, False)
    assert result.outcome == "unknown"
    assert peer.active["RootKey"] == prepared.plan.root_key
    fields = peer.response.split("|")
    fields[field] = "foreign"
    assert target.receive("|".join(fields)).outcome == "unknown"
    assert target.receive(peer.response).facts == prepared
    assert len(peer.roots) == 1


@pytest.mark.parametrize("action", ["stage_batch", "prepare_root", "discard_root"])
def test_lost_receipt(action):
    peer = RootPeer()
    target = TargetAdapter(uuid4(), peer)
    plan = target.plan(uuid4(), 1, "", *notebook())
    if action == "stage_batch":
        peer.lose = True
        result = target.stage_batch(plan, 0)
        assert result.index == 0
    else:
        assert target.stage_batch(plan, 0).outcome == "confirmed"
        if action == "prepare_root":
            peer.lose = True
            result = target.prepare_root(plan)
        else:
            prepared = target.prepare_root(plan).facts
            peer.lose = True
            result = target.discard_root(prepared)
    assert result.action == action and result.outcome == "unknown"
    assert target.receive(None).outcome == "unknown"
    assert target.receive(peer.response[:-1]).outcome == "unknown"
    late = target.receive(peer.response)
    assert late.outcome == "confirmed" and late.action == action
    assert len(peer.sent) == 1 and len(peer.created) <= 1


def test_transport_failure_keeps_the_effect_until_exact_termination():
    peer = RootPeer()
    target = TargetAdapter(uuid4(), peer)
    plan = stage(target, notebook())
    peer.raise_after = True
    assert target.prepare_root(plan).outcome == "unknown"
    assert len(peer.created) == 1
    target.end_target(uuid4())
    assert target.receive(peer.response).outcome == "confirmed"
    target.end_target(target.target_id)
    with pytest.raises(ValueError, match="ended"):
        target.plan(uuid4(), 2, "", *notebook())


def test_stage_late_receipt_continues_without_retransmitting():
    from onec_runtime.application.worker.publication import Publisher
    from onec_runtime.domain.worker.catalog import WorkerCatalog
    from worker_target import Points, Target

    peer = RootPeer()
    target = TargetAdapter(uuid4(), peer)
    catalog = WorkerCatalog(uuid4())
    publisher = Publisher(catalog)
    peer.lose = True
    result = publisher.publish(
        catalog.snapshot(), *notebook(), target=target, points=Points(Target()), policy="strict",
    )
    assert result.status == "unknown" and not peer.created
    bad = publisher.reconcile(result.attempt_id, target.receive(peer.response[:-1]))
    assert bad.status == "unknown" and not peer.created
    late = publisher.reconcile(result.attempt_id, target.receive(peer.response))
    assert late.status == "confirmed" and len(peer.sent) == len(peer.created) == 1
    assert peer.active["RootKey"] == late.snapshot.generation.root_key
    assert peer.active["Exports"]["Items"] == ["F"]



@pytest.mark.parametrize("through_store", [False, True])
def test_ended_target_rejects_delayed_swap_receipt(through_store):
    from onec_runtime.infrastructure.worker.registrations import RegistrationStore

    peer = RootPeer()
    store = RegistrationStore(uuid4())
    target = TargetAdapter(store.target_id, peer, store)
    prepared = prepare(target, notebook())
    peer.lose = True
    assert target.swap_root(prepared, False).outcome == "unknown"
    owner = store if through_store else target
    owner.end_target(target.target_id)
    with pytest.raises(ValueError, match="ended"):
        target.receive(peer.response)


def test_ended_store_cannot_dispatch_staged_bytes():
    from onec_runtime.infrastructure.worker.registrations import RegistrationStore

    peer = RootPeer()
    store = RegistrationStore(uuid4())
    target = TargetAdapter(store.target_id, peer, store)
    plan = target.plan(uuid4(), 1, "", *notebook())
    store.end_target(target.target_id)
    with pytest.raises(ValueError, match="ended"):
        target.stage_batch(plan, 0)
    assert peer.sent == []
