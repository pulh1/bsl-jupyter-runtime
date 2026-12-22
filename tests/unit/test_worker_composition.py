import pytest

from worker_cell_cases import cell
from onec_runtime.domain.worker.composition import (
    ModuleOrigin, SelectedModule, compose, replace_modules,
)
from onec_runtime.domain.worker.methods import merge_methods


def test_replace_only_incoming_methods():
    a = cell("Процедура F() КонецПроцедуры\nПроцедура G() КонецПроцедуры", "A", 1)
    b = cell("Процедура g() КонецПроцедуры\nПроцедура H() КонецПроцедуры", "B", 2)
    delta = merge_methods(a, b)
    assert tuple(m.name for m in delta.bindings) == ("F", "g", "H")
    assert delta.bindings == (a[0], *b)
    assert delta.added == (b[1],)
    assert delta.replaced == (b[0],)
    replay = merge_methods(delta.bindings, a)
    assert replay.bindings == (*a, b[1])
    assert replay.replaced == (a[1],)
    rebound = merge_methods(a, cell("// comment\n" + a[0].source.text, "A", 2))
    assert not rebound.changed
    assert rebound.bindings[0].source.ref.revision == 2


def selected(name, expression, *others, temporary=False):
    from worker_cases import compiled_module
    module = compiled_module(
        name, f"Функция F() Экспорт\nВозврат {expression};\nКонецФункции",
        available=others,
    )
    return SelectedModule(module, ModuleOrigin.TEMPORARY if temporary else ModuleOrigin.PROJECT)


def test_wiring_is_order_independent():
    a = selected("А", "Б.F()", "Б")
    b = selected("Б", "А.F() + Б.F()", "А")
    assert compose((), (a, b)) == compose((), (b, a))
    assert compose((), (a,)).wiring[0].kind == "original"


def test_mixed_module_cycle():
    a = selected("А", "Б.F()", "Б")
    b = selected("Б", "А.F() + Б.F()", "А", temporary=True)
    graph = compose((), (a, b))
    assert compose((), (b, a)) == graph
    assert {(e.source, e.name) for e in graph.wiring} == {("А", "Б"), ("Б", "Б"), ("Б", "А")}
    assert all(e.kind == "overloaded" for e in graph.wiring)


def test_missing_export_does_not_split_receiver():
    a = selected("А", "М.F() + М.H()", "М")
    m = selected("М", "1")
    graph = compose((), (m, a))
    edge, = graph.wiring
    assert (edge.name, edge.kind) == ("М", "overloaded")
    assert ("М", "H") not in graph.exports
    assert ("М", "F") in graph.exports


def test_project_revision_can_replace_temporary_module():
    temporary = selected("А", "1", temporary=True)
    project = selected("а", "2")
    assert replace_modules((temporary,), (project,)) == (project,)


def test_temporary_module_cannot_replace_project_revision():
    project = selected("А", "1")
    temporary = selected("а", "1", temporary=True)
    with pytest.raises(ValueError, match="origin"):
        replace_modules((project,), (temporary,))
