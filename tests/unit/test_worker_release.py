from dataclasses import replace
from uuid import uuid4

import pytest

from worker_cell_cases import cell
from worker_target import Target, Points
from onec_runtime.application.worker.artifacts import build_artifacts
from onec_runtime.application.worker.publication import Publisher
from onec_runtime.application.worker.release import Releaser
from onec_runtime.domain.worker.catalog import CatalogError, WorkerCatalog
from onec_runtime.domain.worker.composition import compose
from onec_runtime.infrastructure.worker.epf import EpfPacker


def generations():
    catalog = WorkerCatalog(uuid4())
    target = Target()
    points = Points(target)
    packer = EpfPacker()
    publisher = Publisher(catalog)

    def publish(value):
        before = catalog.snapshot()
        decls = cell(f"Функция F()\nВозврат {value};\nКонецФункции", "А", value)
        graph = compose(decls, ())
        result = publisher.publish(
            before, graph, build_artifacts(before, graph, packer, ""), target=target,
            points=points, policy="strict", make_handle=lambda *_: object(),
        )
        assert result.status == "confirmed"
        return result

    return catalog, target, points, Releaser(catalog), publish


def test_last_pin_removes_exact_old_root():
    catalog, target, points, releases, publish = generations()
    publish(1)
    g2 = publish(2)
    a, b = catalog.retain(), catalog.retain()
    root2 = target.active
    root2.state["check"] = 123
    g3 = publish(3)
    c = catalog.retain()
    publish(4)
    with pytest.raises(CatalogError):
        releases.release_handle(g2.handle, target=target, points=points)
    for pin in (c, b):
        assert releases.release(pin, target=target, points=points).status == "confirmed"
    assert g3.snapshot.generation.root_key not in target.retained
    assert target.retained[root2.key] is root2
    assert target.retained[root2.key].state["check"] == 123
    assert releases.release(a, target=target, points=points).status == "confirmed"
    assert not target.retained and target.events.count("release_root") == 2
    assert len(points.active) == 1
    with pytest.raises(CatalogError):
        releases.release(a, target=target, points=points)


def test_release_does_not_disconnect():
    catalog, target, points, releases, publish = generations()
    first = publish(1)
    pin = catalog.retain()
    assert releases.release_handle(first.handle, target=target, points=points).status == "confirmed"
    assert catalog.snapshot() is first.snapshot
    publish(2)
    releases.release(pin, target=target, points=points)
    registrations = list(target.sent)
    publish(1)
    assert len(registrations) == 2 and target.sent == registrations


def test_late_release_receipt():
    catalog, target, points, releases, publish = generations()
    publish(1)
    pin = catalog.retain()
    current = publish(2)
    target.lost.add("release_root")
    result = releases.release(pin, target=target, points=points)
    assert result.status == "unknown"
    with pytest.raises(CatalogError):
        catalog.snapshot()
    for wrong in (replace(target.late, target_id=uuid4()), replace(target.late, facts="other"),
                  replace(target.late, attempt_id=uuid4())):
        assert releases.reconcile(result.operation_id, wrong).status == "unknown"
    assert releases.reconcile(result.operation_id, target.late).status == "confirmed"
    assert catalog.snapshot() is current.snapshot
    assert target.events.count("release_root") == 1


def test_release_debt_only_retries_rejected_stage():
    catalog, target, points, releases, publish = generations()
    publish(1)
    pin = catalog.retain()
    publish(2)
    target.reject.add("release_root")
    failed = releases.release(pin, target=target, points=points)
    assert failed.status == "rejected"
    count = target.events.count("points")
    target.reject.clear()
    assert releases.reconcile(failed.operation_id).status == "confirmed"
    assert target.events.count("points") == count
    assert target.events.count("release_root") == 2


def test_release_late_point_evidence():
    from onec_runtime.application.worker.ports import Evidence
    catalog, target, points, releases, publish = generations()
    publish(1)
    pin = catalog.retain()
    publish(2)
    target.lost.add("points")
    lost = releases.release(pin, target=target, points=points)
    assert lost.status == "unknown"
    receipt = Evidence("points", lost.operation_id, target.target_id, "confirmed")
    assert releases.reconcile(lost.operation_id, receipt).status == "confirmed"
    assert points.observed == [("points", "confirmed")]
