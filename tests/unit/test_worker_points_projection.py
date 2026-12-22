from uuid import uuid4

from worker_cases import compiled_module
from worker_cell_cases import cell
from worker_target import Points, Target

from onec_runtime.application.worker.artifacts import build_artifacts
from onec_runtime.application.worker.publication import Publisher
from onec_runtime.domain.worker.catalog import WorkerCatalog
from onec_runtime.domain.worker.composition import ModuleOrigin, SelectedModule, compose
from onec_runtime.execution.worker_points import map_generated_line, resolve_source_line
from onec_runtime.infrastructure.worker.epf import EpfPacker


def published(methods=(), modules=()):
    catalog, target = WorkerCatalog(uuid4()), Target()
    graph = compose(methods, modules)
    before = catalog.snapshot()
    artifacts = build_artifacts(before, graph, EpfPacker(), "// 🍒\n")
    return Publisher(catalog).publish(
        before, graph, artifacts, target=target, points=Points(target), policy="strict"
    ).snapshot


def test_notebook_uses_each_exact_placement_and_keeps_physical_fallback():
    methods = cell(
        "Процедура F()\rX=1;\rКонецПроцедуры\r\n\r\n"
        "Процедура G()\r\nY=2;\r\nКонецПроцедуры", "A", 2,
    )
    view = published(methods)
    ref = methods[0].source.ref
    assert resolve_source_line(view, "Worker", ref, 6).generated_line == 6
    assert resolve_source_line(view, "Worker", ref, 4).reason == "unmapped_source_line"
    assert resolve_source_line(view, "Worker", ref, 10).reason == "line_out_of_range"
    hit = map_generated_line(view, "Worker", 6)
    assert (hit.source, hit.line) == (ref, 6)
    for line in (1, 2):
        fallback = map_generated_line(view, "Worker", line)
        assert fallback.physical_line == line and fallback.source is fallback.line is None


def test_two_methods_on_one_author_line_are_ambiguous():
    methods = cell(
        "Процедура F() Экспорт КонецПроцедуры Процедура G() Экспорт КонецПроцедуры",
        "A", 2,
    )
    result = resolve_source_line(published(methods), "Worker", methods[0].source.ref, 1)
    assert result.reason == "ambiguous_line_mapping"


def test_module_projection_skips_service_insertions_and_keeps_revision():
    text = "Функция F() Экспорт\r\n    Возврат М.Данные();\rКонецФункции\r"
    old = compiled_module("М", text, 3)
    new = compiled_module("М", text, 4)
    for module in (old, new):
        view = published(modules=(SelectedModule(module, ModuleOrigin.PROJECT),))
        line = module.executable.text[:module.executable.text.index("Возврат")].count("\n") + 1
        assert line > 2
        assert resolve_source_line(view, "м", module.source.ref, 2).generated_line == line
        assert map_generated_line(view, "м", line).source is module.source.ref
        assert map_generated_line(view, "м", 1).source is None
        assert resolve_source_line(view, "м", module.source.ref, 4).reason == "unmapped_source_line"
    assert resolve_source_line(view, "м", old.source.ref, 2).reason == "source_identity_mismatch"
