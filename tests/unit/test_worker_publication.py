from uuid import uuid4

import pytest

from worker_cell_cases import cell
from worker_target import Points, Target
from onec_runtime.application.worker.ports import Evidence, PreparedRoot, TargetPlan
from onec_runtime.application.worker.artifacts import build_artifacts
from onec_runtime.application.worker.publication import Publisher
from onec_runtime.domain.worker.catalog import WorkerCatalog
from onec_runtime.domain.worker.composition import compose
from onec_runtime.infrastructure.worker.epf import EpfPacker


def test_evidence_for_multiple_batches():
    attempt = uuid4()
    plan = TargetPlan(attempt, 3, "old", "new", "manifest", 2)
    first = Evidence("stage_batch", attempt, "confirmed", index=0)
    assert first.matches(plan, "stage_batch", 0)
    assert not first.matches(plan, "stage_batch", 1)
    assert not first.matches(plan, "swap_root", None)
    assert "manifest" not in repr(PreparedRoot(plan, ()))


def environment():
    catalog = WorkerCatalog()
    target = Target()
    points = Points(target)
    publisher = Publisher(catalog)
    snapshot = catalog.snapshot()
    decls = cell("Процедура F()\nСообщить(1);\nКонецПроцедуры", "A", 1)
    graph = compose(decls, ())
    packed = build_artifacts(snapshot, graph, EpfPacker(), "")

    def run():
        return publisher.publish(snapshot, graph, packed, target=target, points=points, policy="strict")

    return catalog, target, points, publisher, run


def test_order():
    catalog, target, points, _, run = environment()
    result = run()
    assert target.events == ["stage_batch", "prepare_root", "points", "swap_root", "commit_points"]
    assert result.status == "confirmed"
    assert result.snapshot is catalog.snapshot()
    assert points.active[0] is result.snapshot
    assert points.active[0].generation.root_key == target.active.key
    assert "private" not in repr(result)
    assert "Сообщить" not in repr(result)
    assert run().status == "rejected"
    assert target.plan_count == 1


@pytest.mark.parametrize("action", ["stage_batch", "prepare_root", "points", "swap_root"])
def test_each_phase_outcome(action):
    catalog, target, points, _, run = environment()
    target.reject.add(action)
    result = run()
    assert result.status == "rejected"
    assert catalog.snapshot().generation is None
    assert not target.prepared and not target.active and not points.active
    if action == "swap_root":
        assert target.events[-2:] == ["restore", "discard_root"]
        assert target.initializations == 1


def test_plan_refusal_never_sends():
    catalog, target, _, _, run = environment()
    target.ended = True
    assert run().status == "rejected"
    assert not target.events and catalog.snapshot().generation is None
