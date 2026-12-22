from uuid import uuid4

import pytest

from onec_runtime.domain.worker.catalog import WorkerCatalog
from onec_runtime.domain.worker.generation import Confirmation
from onec_runtime.infrastructure.worker.registrations import RegistrationStore
from onec_runtime.infrastructure.worker.target import TargetAdapter
from worker_target_cases import RootPeer, candidate, prepare, selected, stage


def test_create_all_then_wire():
    graph, artifacts = candidate(
        selected("А", "Б.F()", "Б"), selected("Б", "А.F() + Б.F()", "А", temporary=True),
    )
    peer = RootPeer()
    target = TargetAdapter(uuid4(), peer)
    prepared = prepare(target, (graph, artifacts))
    assert not peer.active
    assert target.swap_root(prepared, False).outcome == "confirmed"
    objects = peer.active["Modules"]
    assert set(objects) == {"А", "Б"}
    for edge in graph.wiring:
        assert objects[edge.source][edge.field] is objects[edge.name]
    assert peer.active["Exports"]["Items"] == ["А.F", "Б.F"]
    assert list(peer.context) == ["RuntimeWorkerActiveGeneration"]


def test_project_module_without_original():
    peer = RootPeer()
    target = TargetAdapter(uuid4(), peer)
    source = selected("Расчет", "Скидки.F()", "Скидки")
    unresolved = stage(target, candidate(source))
    assert target.prepare_root(unresolved).outcome == "rejected"
    first = prepare(target, candidate(source, selected("Скидки")), 2)
    assert target.swap_root(first, False).outcome == "confirmed"
    assert peer.lookups == ["Скидки"]


def test_original_is_not_shadowed_by_a_local_of_the_preparation_instruction():
    peer = RootPeer()
    peer.configuration["ОбъектыWorker"] = object()
    target = TargetAdapter(uuid4(), peer)
    graph, artifacts = candidate(selected("А", "ОбъектыWorker.F()", "ОбъектыWorker"))
    prepared = prepare(target, (graph, artifacts))
    assert target.swap_root(prepared, False).outcome == "confirmed"
    assert peer.active["Modules"]["А"][graph.wiring[0].field] is peer.configuration["ОбъектыWorker"]


def test_temporary_name_conflict_at_target():
    peer = RootPeer()
    peer.configuration["Скидки"] = {}
    target = TargetAdapter(uuid4(), peer)
    plan = stage(target, candidate(selected("А"), selected("Скидки", temporary=True)))
    assert target.prepare_root(plan).outcome == "rejected"
    assert peer.created == []
    assert not peer.context


def test_manifest_includes_origin_and_revision():
    plans = []
    for temporary, revision in ((False, 1), (False, 2), (True, 1), (True, 1)):
        target = TargetAdapter(uuid4(), RootPeer())
        plans.append(target.plan(
            uuid4(), 1, "", *candidate(selected("М", temporary=temporary, revision=revision)),
        ).manifest_id)
    assert len(set(plans)) == 3
    assert plans[-1] == plans[-2]


def test_initializer_once():
    peer = RootPeer()
    target = TargetAdapter(uuid4(), peer)
    first = prepare(target, candidate(selected("А")))
    assert target.swap_root(first, False).outcome == "confirmed"
    active = peer.active
    second = prepare(target, candidate(selected("А")), 2, first.plan.root_key)
    assert second.plan.batch_count == 0
    active["RootKey"] = "foreign"
    assert target.swap_root(second, True).outcome == "rejected"
    assert target.discard_root(second).outcome == "confirmed"
    assert peer.active is active and not peer.retained
    assert len(peer.created) == 2
    assert list(peer.context) == ["RuntimeWorkerActiveGeneration"]


def test_hold_without_execution_frame():
    peer = RootPeer()
    peer.configuration["Скидки"] = {"original": True}
    target = TargetAdapter(uuid4(), peer)
    catalog = WorkerCatalog(uuid4())

    def publish(*modules):
        graph, artifacts = candidate(*modules)
        attempt = uuid4()
        current = catalog.snapshot()
        generation = catalog.begin(attempt, current.version, target.target_id)
        previous = current.generation.root_key if current.generation else ""
        prepared = prepare(target, (graph, artifacts), generation, previous, attempt)
        swapped = target.swap_root(prepared, catalog.retains_previous(attempt))
        assert swapped.outcome == "confirmed"
        plan = swapped.facts.plan
        catalog.confirm(attempt, Confirmation(
            graph, artifacts.layout, plan.root_key, plan.manifest_id, swapped.facts.registrations,
        ))
        return catalog.finish(attempt).generation

    a = selected("А")
    b = selected("Расчеты", "Скидки.F()", "Скидки")
    publish(a)
    g2 = publish(a, b)
    catalog.retain()
    original = peer.active
    original["Modules"]["А"]["marker"] = 42
    g3 = publish(a, b, selected("Скидки"))
    catalog.retain()
    middle = peer.active
    g4 = publish(selected("А", "2"), b, selected("Скидки"))
    assert peer.retained[g2.root_key] is original
    assert peer.retained[g3.root_key] is middle
    assert original["Modules"]["А"]["marker"] == 42
    field = g2.composition.wiring[0].field
    assert original["Modules"]["Расчеты"][field] is peer.configuration["Скидки"]
    assert middle["Modules"]["Расчеты"][field] is middle["Modules"]["Скидки"]
    assert peer.active["Modules"]["Расчеты"] is not middle["Modules"]["Расчеты"]
    assert target.release_root(g4, uuid4()).outcome == "rejected"
    peer.lose = True
    operation = uuid4()
    assert target.release_root(g3, operation).outcome == "unknown"
    assert list(peer.retained) == [g2.root_key]
    assert target.receive(peer.response.replace(str(operation), str(uuid4()))).outcome == "unknown"
    assert target.receive(peer.response).facts == g3.root_key
    assert target.release_root(g2, uuid4()).outcome == "confirmed"
    assert not peer.retained


def test_compilation_failure_quarantines_only_the_failed_registration():
    peer = RootPeer()
    target = TargetAdapter(uuid4(), peer)
    modules = candidate(selected("А"), selected("Б"))
    plan = stage(target, modules)
    peer.fail_creation = 1
    assert target.prepare_root(plan).outcome == "rejected"
    with pytest.raises(ValueError, match="compilation"):
        target.plan(uuid4(), 2, "", *modules)
    assert target.plan(uuid4(), 3, "", *candidate(selected("А"))).batch_count == 0


def test_registration_store_is_not_transferable_between_targets():
    with pytest.raises(ValueError, match="target"):
        TargetAdapter(uuid4(), RootPeer(), RegistrationStore(uuid4()))


def test_release_does_not_disconnect():
    from onec_runtime.application.worker.publication import Publisher
    from onec_runtime.application.worker.release import Releaser
    from worker_target import Points, Target

    peer = RootPeer()
    target = TargetAdapter(uuid4(), peer)
    catalog = WorkerCatalog(uuid4())
    publisher = Publisher(catalog)
    points = Points(Target())

    def publish(expression):
        result = publisher.publish(
            catalog.snapshot(), *candidate(selected("А", expression)),
            target=target, points=points, policy="strict",
        )
        assert result.status == "confirmed"
        return result.snapshot.generation.registrations[0]

    first = publish("1")
    pin = catalog.retain()
    second = publish("2")
    result = Releaser(catalog).release(pin, target=target, points=points)
    assert result.status == "confirmed" and not peer.retained
    assert publish("1") == first
    assert peer.sent == [[first.artifact_sha256], [second.artifact_sha256]]
    assert len(peer.created) == 3


def test_rejected_switch_preserves_older_reference_with_the_same_key():
    peer = RootPeer()
    target = TargetAdapter(uuid4(), peer)
    first = prepare(target, candidate(selected("А")))
    assert target.swap_root(first, False).outcome == "confirmed"
    active = peer.active
    already_retained = object()
    peer.context["__OnecWorkerRetainedRoots"] = {first.plan.root_key: already_retained}
    second = prepare(target, candidate(selected("А")), 2, first.plan.root_key)
    assert target.swap_root(second, True).outcome == "rejected"
    assert peer.active is active
    assert peer.retained[first.plan.root_key] is already_retained
