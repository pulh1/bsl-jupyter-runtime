from collections import Counter
from uuid import uuid4

from worker_cell_cases import cell

from onec_runtime.application.worker import artifacts
from onec_runtime.application.worker.artifacts import build_artifacts
from onec_runtime.bsl.language.lexer import tokenize
from onec_runtime.bsl.language.parser_target import PythonParserTarget
from onec_runtime.domain.worker.catalog import WorkerCatalog
from onec_runtime.domain.worker.composition import compose
from onec_runtime.domain.worker.generation import PreparedGeneration
from onec_runtime.infrastructure.worker.epf import EpfPacker, read_worker_source
from onec_runtime.infrastructure.worker.notebook import notebook_header


def test_support_once():
    methods = cell(
        "Процедура F() Сообщить(М.Сумма(Ставка, А[1])); КонецПроцедуры", "A", 1
    ) + cell("Процедура G() Сообщить(М.Сумма(А[2])); КонецПроцедуры", "B", 2)
    composition = compose(methods, ())
    built = build_artifacts(
        WorkerCatalog().snapshot(), composition, EpfPacker(), notebook_header()
    )
    worker, = built.modules
    assert worker.name == "Worker"
    assert composition.exports == (("Worker", "F"), ("Worker", "G"))
    text = read_worker_source(worker.packed.payload)
    module = PythonParserTarget.from_generated().parse_tokens_ast(tokenize(text), "Модуль")
    fields = [variable for decl in module.Declarations for variable in decl.Variables]
    assert [v.Name for v in fields].count("__Jupyter1C_Переменные") == 1
    assert all(not v.Export for v in fields)
    declarations = [method.Declaration for method in module.Elements.Items]
    definitions = Counter(d.Name for d in declarations)
    for helper in ("ГлобальныйКонтекст", "ПолучитьКорень", "ПолучитьПолучатель", "Сообщить"):
        name = "__Jupyter1C_" + helper
        assert definitions[name] == 1
        assert name in methods[0].executable.text
    assert {d.Name for d in declarations if d.Export} == {
        "__Jupyter1C_ВойтиВОкружение", "__Jupyter1C_ВыйтиИзОкружения", "F", "G",
    }
    assert worker.code is built.layout
    for placement in worker.code.placements:
        assert text[placement.start:placement.span.end] == placement.method.executable.text


def test_rebound_layout_reused_then_two_edits_assemble_once(monkeypatch):
    catalog, packer = WorkerCatalog(), EpfPacker()
    initial = catalog.snapshot()
    body = "Процедура F() КонецПроцедуры\nПроцедура G() КонецПроцедуры"
    chosen = compose(cell(body, "A", 1), ())
    first = build_artifacts(initial, chosen, packer, notebook_header())
    key = uuid4()
    catalog.begin(key, initial.version)
    catalog.propose(key, PreparedGeneration(chosen, first.layout, "G1", "manifest", ()))
    catalog.confirm(key)
    before = catalog.finish(key)
    delta = catalog.plan_methods(before, cell("// extra\n" + body, "A", 2))
    attempt = uuid4()
    catalog.begin_rebind(attempt, before.version, delta)
    after = catalog.rebind(attempt)

    layouts = []
    assemble = artifacts.assemble_notebook

    def counted(*args):
        layout = assemble(*args)
        layouts.append(layout)
        return layout

    monkeypatch.setattr(artifacts, "assemble_notebook", counted)
    unchanged = catalog.plan_modules(after, ())
    same = build_artifacts(after, unchanged, packer, notebook_header())
    assert layouts == []
    assert same.modules[0].packed is first.modules[0].packed
    assert same.layout.placements[1].method is after.bindings[1]
    assert first.layout.placements[1].method is before.bindings[1]
    edits = cell(
        "Процедура F() X=100; КонецПроцедуры\nПроцедура H() КонецПроцедуры", "B", 1
    )
    changed = compose(catalog.plan_methods(after, edits).bindings, after.modules)
    rebuilt = build_artifacts(after, changed, packer, notebook_header())
    assert layouts == [rebuilt.layout]
    assert rebuilt.layout.placements[1].method is after.bindings[1]
    assert rebuilt.layout.placements[1].start > same.layout.placements[1].start


def test_different_header_moves_reused_methods():
    catalog, packer = WorkerCatalog(), EpfPacker()
    initial = catalog.snapshot()
    chosen = compose(cell("Процедура F() КонецПроцедуры", "A", 1), ())
    first = build_artifacts(initial, chosen, packer, "// OLD\n")
    key = uuid4()
    catalog.begin(key, initial.version)
    catalog.propose(key, PreparedGeneration(chosen, first.layout, "G1", "manifest", ()))
    catalog.confirm(key)
    before = catalog.finish(key)
    replacement = "// Новый 🐍\n"
    rebuilt = build_artifacts(before, catalog.plan_modules(before, ()), packer, replacement)
    assert rebuilt.layout.placements[0].start == len(replacement)
    assert rebuilt.layout.text == replacement + chosen.methods[0].executable.text
