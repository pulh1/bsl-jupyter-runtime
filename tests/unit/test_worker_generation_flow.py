"""The stage-two service exercised through the actual instruction and receipt adapters."""
from uuid import uuid4

import pytest

from test_bsl_module_catalog_lazy import _add_metadata
from test_worker_service import ports, worker, METHOD
from worker_cases import module
from worker_cell_cases import cell
from worker_target_cases import RootPeer

from onec_runtime.application.worker.inputs import TemporaryModule
from onec_runtime.bsl.compilation.assembly.coordinates import project_layout
from onec_runtime.bsl.source.coordinates import LineIndex, SourceSpan
from onec_runtime.domain.worker.catalog import CatalogError
from onec_runtime.infrastructure.worker.target import TargetAdapter
from onec_runtime.worker_models import WorkerModuleUnit


def method(name, value):
    return f"Функция {name}()\n    Возврат {value};\nКонецФункции\n"


def revisions():
    methods = method("F", 42) + method("G", 1)
    return (
        cell("Сумма = 1;\n" + methods, "A", 1),
        cell("Сумма = 2;\nСумма = Сумма + 1;\n" + methods, "A", 2),
    )


def line_of_return(view, slot=0):
    layout = view.layout
    offset = layout.text.index("Возврат", layout.placements[slot].start)
    part, = project_layout(layout, SourceSpan(offset, offset + 1))
    hit, = part.projection.hits
    assert part.source.text[hit.origin.start:hit.origin.end] == "В"
    return LineIndex(part.source.text).offset_to_line_column(hit.origin.start)[0]


def test_generation_walk(tmp_path):
    for name in ("Расчёты", "Скидки"):
        _add_metadata(tmp_path, name)
    service = worker(tmp_path)
    peer = RootPeer()
    peer.configuration["Скидки"] = original = object()
    p = ports(TargetAdapter(uuid4(), peer))
    a1, a2 = revisions()
    assert service.publish_methods(a1, **p).snapshot.generation.number == 1
    assert service.publish_methods(a2, **p).status == "unchanged"
    source = module("Расчёты", METHOD.replace("7", "Скидки.F()"))
    g2 = service.load_modules((WorkerModuleUnit(source),), **p).snapshot
    assert g2.generation.number == 2
    hold2 = service.retain(g2)
    first = peer.active
    edge, = g2.generation.composition.wiring
    assert first["Modules"]["Расчёты"][edge.field] is original

    g3 = service.load_modules((module("Скидки", METHOD),), **p).snapshot
    hold3 = service.retain(g3)
    assert g3.generation.number == 3 and g3.modules[0] is g2.modules[0]
    second = peer.active
    assert second["Modules"]["Расчёты"][edge.field] is second["Modules"]["Скидки"]
    assert len(peer.sent[-1]) == 1

    new = cell(method("F", "41 + 1234") + method("H", 8), "B", 2)
    g4 = service.publish_methods(new, **p).snapshot
    assert g4.generation.number == 4 and len(peer.sent[-1]) == 1
    assert g4.layout.placements[1].start > g3.layout.placements[1].start
    assert g4.bindings[1] is a2[1]
    assert line_of_return(g4, 1) == line_of_return(g3, 1)
    assert peer.retained[g2.generation.root_key] is first
    assert peer.retained[g3.generation.root_key] is second

    replay = service.publish_methods(a1, **p)
    assert replay.snapshot.bindings == (*a1, new[1])
    for pin in (hold3, hold2):
        assert service.release(pin, **p).status == "confirmed"
    assert not peer.retained


def test_map_only_then_module_then_method():
    service, p = worker(), ports()
    a1, a2 = revisions()
    service.publish_methods(a1, **p)
    before = service.retain()
    actions = list(p["target"].events)
    assert service.publish_methods(a2, **p).status == "unchanged"
    rebound = service.retain()
    assert before.snapshot.generation is rebound.snapshot.generation
    assert p["target"].events == actions
    assert line_of_return(before.snapshot) == 3
    assert line_of_return(rebound.snapshot) == 4
    service.load_modules((TemporaryModule("А", METHOD),), **p)
    assert line_of_return(service.snapshot()) == 4
    service.publish_methods(cell(method("H", 8), "C", 1), **p)
    assert line_of_return(service.snapshot()) == 4
    assert line_of_return(before.snapshot) == 3
    prior = service.snapshot()
    p["target"].reject.add("swap_root")
    assert service.publish_methods(cell(method("F", 9), "B", 1), **p).status == "rejected"
    assert service.snapshot() is prior


@pytest.mark.parametrize("reverse", [False, True])
def test_mixed_module_publication(tmp_path, reverse):
    _add_metadata(tmp_path, "Расчёты")
    service = worker(tmp_path)
    peer = RootPeer()
    p = ports(TargetAdapter(uuid4(), peer))
    args = (module("Расчёты", METHOD.replace("7", "ПробныеСкидки.F()")),
            TemporaryModule("ПробныеСкидки", METHOD.replace("7", "Расчёты.F()")))
    result = service.load_modules(args[::-1] if reverse else args, **p)
    assert result.status == "confirmed"
    hold = service.retain()
    for edge in result.snapshot.generation.composition.wiring:
        assert peer.active["Modules"][edge.source][edge.field] is peer.active["Modules"][edge.name]
    update = TemporaryModule("ПробныеСкидки", METHOD)
    assert service.load_modules((update,), **p).status == "confirmed"
    assert len(peer.sent[-1]) == 1
    current = service.snapshot()
    peer.configuration["Конфликт"] = object()
    packet = (TemporaryModule("Добавка", METHOD), TemporaryModule("Конфликт", METHOD))
    assert service.load_modules(packet, **p).status == "rejected"
    assert service.snapshot() is current
    assert "Добавка" not in peer.active["Modules"]
    assert service.release(hold, **p).status == "confirmed"


def test_temporary_lifetime_and_unknown_isolation():
    service, p = worker(), ports()
    first = service.load_modules((TemporaryModule("А", METHOD),), **p)
    pin = service.retain()
    p["target"].lost.add("swap_root")
    new = TemporaryModule("А", METHOD.replace("7", "88"))
    lost = service.load_modules((new,), **p)
    assert lost.status == "unknown"
    assert new.text not in repr(lost) and "private/" not in repr(service.status())
    with pytest.raises(CatalogError):
        service.snapshot()
    result = service.reconcile(lost.attempt_id, p["target"].late)
    assert result.status == "confirmed" and pin.snapshot is first.snapshot
    assert result.snapshot.modules[0].compiled.source.text == new.text
    assert pin.snapshot.modules[0].compiled.source.text == METHOD
    assert worker().snapshot().generation is None


def test_compilation_failure_uses_rejected_revision_and_its_map():
    service, peer = worker(), RootPeer()
    p = ports(TargetAdapter(uuid4(), peer))
    first = service.load_modules((TemporaryModule("М", METHOD),), **p)
    peer.fail_creation = len(peer.created)
    peer.failure_position = "2, 1"
    updated = TemporaryModule("М", "// next\r\n" + METHOD.replace("7", "88"))
    failed = service.load_modules((updated,), **p)
    assert failed.status == "rejected"
    assert service.snapshot() is first.snapshot
    diagnostic = failed.diagnostic
    assert diagnostic.module == "М"
    assert (diagnostic.line, diagnostic.column) == (2, 1)
    part, = diagnostic.contributions
    assert part.source.ref.revision == 2 and part.source.text == updated.text
    assert part.projection.hits[0].origin.start == len("// next\r\n")
    assert updated.text not in repr(diagnostic)
    assert "ОшибкаКомпиляции" not in peer.response


def test_notebook_failure_projects_offset_in_second_method():
    service, peer = worker(), RootPeer()
    p = ports(TargetAdapter(uuid4(), peer))
    a = cell(method("F", 123), "A", 1)
    initial = service.publish_methods(a, **p).snapshot
    b = cell(method("H", 456), "B", 2)
    peer.fail_creation = len(peer.created)
    line = initial.layout.text.count("\n") + 3
    peer.failure_position = f"{line},5"
    failed = service.publish_methods(b, **p)
    assert failed.status == "rejected"
    part, = failed.diagnostic.contributions
    assert part.source is b[0].source
    assert part.projection.hits[0].origin.start == part.source.text.index("Возврат")
    assert service.snapshot() is initial
