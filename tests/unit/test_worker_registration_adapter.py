import json
from uuid import uuid4

import pytest

from onec_runtime.infrastructure.worker.registrations import RegistrationStore
from onec_runtime.infrastructure.worker.stage import StageAdapter, ServiceFrame
from worker_target_cases import Debugger, StagePeer, candidate, selected


def service(peer):
    debugger = Debugger(peer)
    return ServiceFrame(debugger, debugger.frame)


def artifacts_for(count):
    return candidate(*(selected(f"Модуль{i}", str(i)) for i in range(count)))[1]


@pytest.mark.parametrize(("count", "sizes"), [(0, []), (1, [1]), (10, [10]), (11, [10, 1])])
def test_batch_boundaries(count, sizes):
    store = RegistrationStore(uuid4())
    artifacts = artifacts_for(count)
    batches = store.missing(artifacts)
    assert [len(batch.entries) for batch in batches] == sizes
    peer = StagePeer()
    stage = StageAdapter(store, service(peer), uuid4(), batches)
    for index, batch in enumerate(batches):
        evidence = stage.stage_batch(batch)
        assert (evidence.index, evidence.outcome) == (index, "confirmed")
    assert [sha for batch in peer.sent for sha in batch] == [
        module.packed.sha256 for module in artifacts.modules
    ]
    assert store.missing(artifacts) == ()


@pytest.mark.parametrize("phase, status", [("upload", "rejected"), ("connect", "unknown")])
def test_partial_stage_receipt(phase, status):
    store, peer = RegistrationStore(uuid4()), StagePeer()
    peer.fail_at = (1, phase)
    artifacts = artifacts_for(3)
    batches = store.missing(artifacts)
    stage = StageAdapter(store, service(peer), uuid4(), batches)
    result = stage.stage_batch(batches[0])
    assert (result.outcome, result.index) == (status, 0)
    assert "private" not in repr(result) and "tempstorage" not in repr(result)
    assert store.confirmed(batches[0].entries[0].registration_name).name == 'Модуль0'
    assert [e.logical_name for e in store.missing(artifacts)[0].entries] == ["Модуль1", "Модуль2"]
    if status == "unknown":
        assert json.loads(peer.response)['failure']['orphan_url'] in store.orphan_urls
        assert len(peer.sent) == 1


def test_reuse_on_same_target_only():
    store, peer = RegistrationStore(uuid4()), StagePeer()
    first = candidate(selected("Расчеты", revision=3))[1]
    other = candidate(selected("Расчеты", "2"))[1]
    again = candidate(selected("Расчеты", revision=4))[1]
    for artifacts in (first, other, again):
        batches = store.missing(artifacts)
        stage = StageAdapter(store, service(peer), uuid4(), batches)
        for batch in batches:
            assert stage.stage_batch(batch).outcome == "confirmed"
    assert peer.sent == [[first.modules[0].packed.sha256], [other.modules[0].packed.sha256]]
    assert store.missing(again) == ()
    assert len(RegistrationStore(uuid4()).missing(again)) == 1
    store.end_target(uuid4())
    assert store.missing(again) == ()
    store.end_target(store.placement_id)
    with pytest.raises(ValueError, match="ended"):
        store.missing(again)


def test_collision_cannot_select_an_unrelated_registration(monkeypatch):
    from onec_runtime.infrastructure.worker import registrations

    store = RegistrationStore(uuid4())
    batches = store.missing(artifacts_for(1))
    stage = StageAdapter(store, service(StagePeer()), uuid4(), batches)
    assert stage.stage_batch(batches[0]).outcome == "confirmed"
    short_name = batches[0].entries[0].registration_name
    monkeypatch.setattr(registrations, "registration_name", lambda *args: short_name)
    with pytest.raises(ValueError, match="collision"):
        store.missing(candidate(selected("Модуль0", "42"))[1])
    with pytest.raises(ValueError, match="collision"):
        store.missing(candidate(selected("Другой", "0"))[1])


def test_stage_correlates_target_and_exact_storage_session():
    store, peer, attempt_id = RegistrationStore(uuid4()), StagePeer(), uuid4()
    artifacts = artifacts_for(1)
    batches = store.missing(artifacts)
    stage = StageAdapter(store, service(peer), attempt_id, batches)
    assert stage.stage_batch(batches[0]).outcome == "confirmed"
    response = peer.response
    other = RegistrationStore(uuid4())
    foreign = StageAdapter(other, service(lambda _: response), attempt_id, other.missing(artifacts))
    assert foreign.stage_batch(foreign.batches[0]).outcome == "unknown"
    assert other.missing(artifacts)
    peer.session = "another"
    new = artifacts_for(2)
    second = StageAdapter(store, service(peer), uuid4(), store.missing(new))
    assert second.stage_batch(second.batches[0]).outcome == "unknown"
    assert store.missing(new)


def test_stage_cannot_alias_a_previously_confirmed_locator():
    store, peer = RegistrationStore(uuid4()), StagePeer()
    first = StageAdapter(store, service(peer), uuid4(), store.missing(artifacts_for(1)))
    assert first.stage_batch(first.batches[0]).outcome == "confirmed"
    url = json.loads(peer.response)["connected"][0]["temp_storage_url"]

    def duplicate(source):
        reply = json.loads(peer(source))
        reply["connected"][0]["temp_storage_url"] = url
        return json.dumps(reply)

    artifacts = artifacts_for(2)
    second = StageAdapter(store, service(duplicate), uuid4(), store.missing(artifacts))
    assert second.stage_batch(second.batches[0]).outcome == "unknown"
    assert store.missing(artifacts)
