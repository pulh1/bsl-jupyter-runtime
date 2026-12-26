from uuid import uuid4

import pytest

from worker_target_cases import adapter
from worker_cell_cases import cell
from worker_target_cases import RootPeer, candidate, prepare, stage


def notebook():
    return candidate(methods=cell("Процедура F() КонецПроцедуры", "A", 1))


@pytest.mark.parametrize("field", range(9))
def test_wrong_receipt(field):
    peer = RootPeer()

    def corrupt(source):
        raw = peer(source)
        if "|swap_root|" in raw:
            fields = raw.split("|")
            fields[field] = "foreign"
            return "|".join(fields)
        return raw

    target = adapter(corrupt)
    prepared = prepare(target, notebook())
    result = target.swap_root(prepared, False)
    assert result.outcome == "unknown"
    assert peer.active["RootKey"] == prepared.plan.root_key
    assert len(peer.roots) == 1


@pytest.mark.parametrize("action", ["stage_batch", "prepare_root", "discard_root"])
def test_lost_receipt(action):
    peer = RootPeer()
    target = adapter(peer)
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
    assert len(peer.sent) == 1 and len(peer.created) <= 1


def test_transport_failure_does_not_repeat_preparation():
    peer = RootPeer()
    target = adapter(peer)
    plan = stage(target, notebook())
    peer.raise_after = True
    assert target.prepare_root(plan).outcome == "unknown"
    assert len(peer.created) == 1


def test_ended_store_cannot_dispatch_staged_bytes():
    from onec_runtime.infrastructure.worker.registrations import RegistrationStore

    peer = RootPeer()
    store = RegistrationStore(uuid4())
    target = adapter(peer, store)
    plan = target.plan(uuid4(), 1, "", *notebook())
    store.end_target(store.placement_id)
    with pytest.raises(ValueError, match="ended"):
        target.stage_batch(plan, 0)
    assert peer.sent == []


def test_old_release_rejection_cannot_settle_later_removal():
    from test_worker_service import METHOD, worker

    peer = RootPeer()
    old = None

    def stale_reply(source):
        raw = peer(source)
        return old or raw

    service = worker(peer=stale_reply)
    service.publish_methods(cell(METHOD, "A", 1))
    pin = service.retain()
    service.publish_methods(cell(METHOD.replace("7", "9"), "A", 2))
    key = pin.snapshot.generation.root_key
    held = peer.retained.pop(key)
    debt = service.release(pin)
    assert debt.status == "rejected"
    old = peer.response
    peer.retained[key] = held
    assert service.reconcile(debt.operation_id).status == "unknown"
    assert key not in peer.retained


def test_old_discard_rejection_cannot_settle_later_removal():
    peer = RootPeer()
    old = None

    def stale_reply(source):
        raw = peer(source)
        return old or raw

    target = adapter(stale_reply)
    prepared = prepare(target, notebook())
    key = f"__OnecWorkerPrepared_{prepared.plan.attempt_id.hex}"
    candidate = peer.context.pop(key)
    assert target.discard_root(prepared).outcome == "rejected"
    old = peer.response
    peer.context[key] = candidate
    assert target.discard_root(prepared).outcome == "unknown"
    assert key not in peer.context
