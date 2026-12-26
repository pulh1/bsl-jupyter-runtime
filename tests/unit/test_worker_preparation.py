from uuid import uuid4

import pytest

from worker_cases import module
from test_bsl_module_catalog_lazy import _add_metadata
from test_worker_metadata import adapter
from onec_runtime.application.worker import preparation
from onec_runtime.application.worker.inputs import PreparationError, RevisionSource, TemporaryModule
from onec_runtime.domain.worker.catalog import WorkerCatalog
from onec_runtime.domain.worker.generation import PreparedGeneration


def method(value):
    return f"Функция F() Экспорт\nВозврат {value};\nКонецФункции"


def confirm(catalog, composition):
    attempt = uuid4()
    catalog.begin(attempt, catalog.snapshot().version)
    catalog.propose(attempt, PreparedGeneration(composition, None, "root", "manifest", ()))
    catalog.confirm(attempt)
    return catalog.finish(attempt)


def prepare(catalog, sources, project=None, revisions=None):
    return preparation.prepare_modules(
        catalog.snapshot(), sources, project, catalog, revisions or RevisionSource(),
    )


def test_lazy_discovery(tmp_path, monkeypatch):
    for name in "АБВГ":
        _add_metadata(tmp_path, name)
    project = adapter(tmp_path)
    catalog = WorkerCatalog()
    first = prepare(catalog, (module("А", method("Б.F()")), module("В", method("1"))), project)
    assert first.wiring[0].kind == "original"
    confirm(catalog, first)
    analyzed = []
    parse = preparation.parse_module

    def observed(source):
        analyzed.append(source.ref.unit_id)
        return parse(source)

    monkeypatch.setattr(preparation, "parse_module", observed)
    second = prepare(catalog, (module("Б", method("Г.F() + В.F()"), 2),), project)
    assert analyzed == ["Б"]
    assert second.modules[0] is first.modules[0]
    assert second.modules[2] is first.modules[1]
    assert second.wiring[0].kind == "overloaded"
    assert any(e.name == "Г" and e.kind == "original" for e in second.wiring)


def test_temporary_without_source_root():
    revisions = RevisionSource()
    catalog = WorkerCatalog()
    a, b = TemporaryModule("А", method("Б.F()")), TemporaryModule("Б", method("1"))
    first = prepare(catalog, (a, b), revisions=revisions)
    assert first.wiring[0].kind == "overloaded"
    assert not catalog.snapshot().modules
    confirm(catalog, first)
    new = prepare(catalog, (b,), revisions=revisions)
    old = first.modules[1].compiled
    current = new.modules[1].compiled
    assert current.source.ref.revision > old.source.ref.revision
    assert current.executable is old.executable
    assert current.source.text == b.text and b.text not in repr(b)


def test_explicit_module_origins(tmp_path):
    _add_metadata(tmp_path, "А")
    catalog = WorkerCatalog()
    project = adapter(tmp_path)
    for package in (
        (), (module("Опечатка", method("1")),), (TemporaryModule("Worker", ""),),
        (TemporaryModule("Метаданные", ""),), (TemporaryModule("1bad", ""),),
        (module("А", ""), TemporaryModule("а", "")), (TemporaryModule("А", ""),),
        (TemporaryModule("Б", "Некорректно("),),
    ):
        with pytest.raises(PreparationError):
            prepare(catalog, package, project)
        assert catalog.snapshot().generation is None
    with pytest.raises(PreparationError):
        prepare(catalog, (module("А", method("1")),))
    a = module("А", method("Б.F()"))
    b = TemporaryModule("Б", method("А.F()"))
    graph = prepare(catalog, (a, b), project)
    other = prepare(catalog, (b, a), project)
    assert other.wiring == graph.wiring and len(graph.wiring) == 2
    assert all(edge.kind == "overloaded" for edge in graph.wiring)
