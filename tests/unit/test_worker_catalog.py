from dataclasses import replace
from uuid import uuid4

import pytest

from worker_cell_cases import cell
from onec_runtime.bsl.compilation.assembly.layout import assemble_notebook
from onec_runtime.domain.worker.catalog import CatalogError, WorkerCatalog
from onec_runtime.domain.worker.composition import compose
from onec_runtime.domain.worker.generation import Confirmation

TEXT = "Процедура F()\nСообщить(1);\nКонецПроцедуры"


def publish(catalog, target, body=TEXT, handle=None):
    before = catalog.snapshot()
    methods = catalog.plan_methods(before, cell(body, "А", 1)).bindings
    key = uuid4()
    number = catalog.begin(key, before.version, target)
    confirmation = Confirmation(
        compose(methods, ()), assemble_notebook(methods, "", "\n"),
        f"root-{number}", f"manifest-{number}", (),
    )
    catalog.confirm(key, confirmation)
    return catalog.finish(key, handle=handle)


def test_empty_before_first_publication():
    catalog = WorkerCatalog(uuid4())
    snapshot = catalog.snapshot()
    assert snapshot.generation is None
    assert snapshot.bindings == snapshot.modules == ()
    with pytest.raises(CatalogError):
        catalog.retain()


def test_same_generation_two_views():
    catalog = WorkerCatalog(uuid4())
    before = publish(catalog, uuid4())
    old = catalog.retain()
    delta = catalog.plan_methods(before, cell("// more\n" + TEXT, "А", 2))
    after = catalog.rebind(before.version, delta)
    assert before.generation is after.generation
    assert before.version < after.version
    assert old.snapshot.layout.placements[0].method.source.ref.revision == 1
    assert after.layout.placements[0].method.source.ref.revision == 2
    assert after.layout.text == before.layout.text
    assert catalog.plan_modules(after, ()).methods == after.bindings


def test_stale_after_rebind():
    catalog = WorkerCatalog(uuid4())
    target = uuid4()
    old = publish(catalog, target)
    delta = catalog.plan_methods(old, cell("// new\n" + TEXT, "А", 2))
    catalog.rebind(old.version, delta)
    with pytest.raises(CatalogError):
        catalog.begin(uuid4(), old.version, target)
    with pytest.raises(CatalogError):
        catalog.rebind(old.version, delta)
    with pytest.raises(CatalogError):
        catalog.retain(old)


def test_one_open_attempt():
    catalog = WorkerCatalog(uuid4())
    target = uuid4()
    before = publish(catalog, target)
    key = uuid4()
    number = catalog.begin(key, before.version, target)
    assert catalog.status().attempt_id == key
    for action in (catalog.snapshot, catalog.retain,
                   lambda: catalog.begin(uuid4(), before.version, target),
                   lambda: catalog.reject(uuid4())):
        with pytest.raises(CatalogError):
            action()
    catalog.reject(key)
    assert catalog.snapshot() is before
    key = uuid4()
    assert catalog.begin(key, before.version, target) > number
    generation = before.generation
    facts = Confirmation(generation.composition, before.layout, "new", "hash", ())
    with pytest.raises(CatalogError):
        catalog.confirm(uuid4(), facts)
    catalog.confirm(key, facts)
    assert catalog.status().confirmed_root == "new"
    with pytest.raises(CatalogError):
        catalog.snapshot()
    with pytest.raises(CatalogError):
        catalog.reject(key)
    assert catalog.finish(key).generation.root_key == "new"


def test_retention_is_per_snapshot():
    catalog = WorkerCatalog(uuid4())
    target = uuid4()
    handle = object()
    first = publish(catalog, target, handle=handle)
    a = catalog.retain()
    b = catalog.retain(first)
    publish(catalog, target)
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
