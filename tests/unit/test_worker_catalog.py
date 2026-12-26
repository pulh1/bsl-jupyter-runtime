from dataclasses import replace
from uuid import uuid4

import pytest

from worker_cell_cases import cell
from onec_runtime.bsl.compilation.assembly.layout import assemble_notebook
from onec_runtime.domain.worker.catalog import CatalogError, WorkerCatalog
from onec_runtime.domain.worker.composition import compose
from onec_runtime.domain.worker.generation import PreparedGeneration

TEXT = "Процедура F()\nСообщить(1);\nКонецПроцедуры"


def publish(catalog, body=TEXT, handle=None):
    before = catalog.snapshot()
    methods = catalog.plan_methods(before, cell(body, "А", 1)).bindings
    key = uuid4()
    number = catalog.begin(key, before.version)
    proposal = PreparedGeneration(
        compose(methods, ()), assemble_notebook(methods, "", "\n"),
        f"root-{number}", f"manifest-{number}", (),
    )
    catalog.propose(key, proposal)
    catalog.confirm(key)
    return catalog.finish(key, handle=handle)


def test_empty_before_first_publication():
    catalog = WorkerCatalog()
    snapshot = catalog.snapshot()
    assert snapshot.generation is None
    assert snapshot.bindings == snapshot.modules == ()
    with pytest.raises(CatalogError):
        catalog.retain()


def test_same_generation_two_views():
    catalog = WorkerCatalog()
    before = publish(catalog)
    old = catalog.retain()
    delta = catalog.plan_methods(before, cell("// more\n" + TEXT, "А", 2))
    key = uuid4()
    proposed = catalog.begin_rebind(key, before.version, delta)
    with pytest.raises(CatalogError):
        catalog.snapshot()
    after = catalog.rebind(key)
    assert after is proposed
    assert before.generation is after.generation
    assert before.version < after.version
    assert old.snapshot.layout.placements[0].method.source.ref.revision == 1
    assert after.layout.placements[0].method.source.ref.revision == 2
    assert after.layout.text == before.layout.text
    assert catalog.plan_modules(after, ()).methods == after.bindings


def test_stale_after_rebind():
    catalog = WorkerCatalog()
    old = publish(catalog)
    delta = catalog.plan_methods(old, cell("// new\n" + TEXT, "А", 2))
    key = uuid4()
    catalog.begin_rebind(key, old.version, delta)
    catalog.rebind(key)
    with pytest.raises(CatalogError):
        catalog.begin(uuid4(), old.version)
    with pytest.raises(CatalogError):
        catalog.begin_rebind(uuid4(), old.version, delta)
    with pytest.raises(CatalogError):
        catalog.retain(old)


def test_one_open_attempt():
    catalog = WorkerCatalog()
    before = publish(catalog)
    key = uuid4()
    number = catalog.begin(key, before.version)
    assert catalog.status().attempt_id == key
    for action in (catalog.snapshot, catalog.retain,
                   lambda: catalog.begin(uuid4(), before.version),
                   lambda: catalog.reject(uuid4())):
        with pytest.raises(CatalogError):
            action()
    catalog.reject(key)
    assert catalog.snapshot() is before
    key = uuid4()
    assert catalog.begin(key, before.version) > number
    generation = before.generation
    facts = PreparedGeneration(generation.composition, before.layout, "new", "hash", ())
    with pytest.raises(CatalogError):
        catalog.propose(uuid4(), facts)
    catalog.propose(key, facts)
    catalog.confirm(key)
    assert catalog.status().confirmed_root == "new"
    with pytest.raises(CatalogError):
        catalog.snapshot()
    with pytest.raises(CatalogError):
        catalog.reject(key)
    assert catalog.finish(key).generation.root_key == "new"


def test_retention_is_per_snapshot():
    catalog = WorkerCatalog()
    handle = object()
    first = publish(catalog, handle=handle)
    a = catalog.retain()
    b = catalog.retain(first)
    publish(catalog)
    for invalid in (lambda: catalog.plan_release_handle(handle),
                    lambda: catalog.plan_release(replace(a)),
                    lambda: catalog.retain(replace(first))):
        with pytest.raises(CatalogError):
            invalid()
    plan = catalog.plan_release(a)
    assert plan.remove_root is None
    with pytest.raises(CatalogError):
        catalog.retain()
    catalog.commit_release(plan)
    with pytest.raises(CatalogError):
        catalog.plan_release(a)
    last = catalog.plan_release(b)
    assert last.remove_root is first.generation
    catalog.commit_release(last)
    with pytest.raises(CatalogError):
        catalog.retain(first)
