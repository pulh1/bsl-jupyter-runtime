"""Measure the actual producers, including cache misses and every staged item."""
from collections import Counter
from functools import wraps
from uuid import uuid4

from test_bsl_module_catalog_lazy import _add_metadata
from test_worker_generation_flow import method, revisions
from test_worker_service import worker, ports, METHOD
from worker_cases import module
from worker_cell_cases import cell
from worker_target_cases import RootPeer
from onec_runtime.application.worker import artifacts, preparation
from onec_runtime.application.worker.inputs import TemporaryModule
from onec_runtime.bsl.compilation.module import emission
from onec_runtime.domain.worker.composition import ModuleOrigin
from onec_runtime.infrastructure.worker import epf
from onec_runtime.infrastructure.worker.target import TargetAdapter


def observe(monkeypatch):
    calls = Counter()

    def count(owner, name, key):
        original = getattr(owner, name)

        @wraps(original)
        def wrapped(*args, **kwargs):
            calls[name, key(*args, **kwargs)] += 1
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, wrapped)

    count(preparation, "parse_module", lambda source: source.ref.unit_id)
    count(emission, "resolve_names", lambda syntax, *_: syntax.source.ref.unit_id)
    count(emission, "_render", lambda text, *_: text)
    # Count the actual object-module container, excluding the enclosing EPF
    # and the independent read-back verification.
    count(epf, "build_container", lambda streams: (
        streams["text"].decode("utf-8-sig").replace("\r\n", "\n") if "text" in streams else None
    ))
    count(artifacts, "assemble_notebook", lambda *_: "Worker")
    return calls


def cost(module, calls, sent):
    source = module.compiled.source
    return (
        calls["parse_module", source.ref.unit_id],
        calls["resolve_names", source.ref.unit_id],
        calls["_render", source.text],
        calls["build_container", module.compiled.executable.text],
        sum(1 for name, _ in sent if name == module.name),
    )


def test_replacement_with_catalog_growth(tmp_path, monkeypatch):
    for name in "АБВГ":
        _add_metadata(tmp_path, name)
    service, p = worker(tmp_path), ports()
    counts = observe(monkeypatch)
    sent = p["target"].sent
    items = (module("А", METHOD.replace("7", "Б.F()")),
             module("Б", METHOD.replace("7", "В.F()")), module("В", METHOD))
    first = service.load_modules(items, **p).snapshot
    a, _, c = first.modules
    assert cost(a, counts, sent) == (1, 1, 1, 1, 1)
    assert cost(c, counts, sent) == (1, 1, 1, 1, 1)
    for revision, value in enumerate(("В.F() + 1", "В.F() + Г.F()"), start=2):
        counts.clear()
        sent.clear()
        b = module("Б", METHOD.replace("7", value), revision)
        view = service.load_modules((b,), **p).snapshot
        assert cost(a, counts, sent) == cost(c, counts, sent) == (0, 0, 0, 0, 0)
        assert cost(view.modules[1], counts, sent) == (1, 1, 1, 1, 1)
    assert any(e.name == "Г" for e in view.generation.composition.wiring)


def test_one_pack_for_method_changes(monkeypatch):
    service, p = worker(), ports()
    a1, a2 = revisions()
    service.publish_methods(a1, **p)
    counts = observe(monkeypatch)
    service.publish_methods(a2, **p)
    assert not counts
    old = service.load_modules((TemporaryModule("А", METHOD),), **p).snapshot
    for code in (method("F", 98765) + method("H", 9), method("F", 9), method("K", 2)):
        counts.clear()
        p["target"].sent.clear()
        view = service.publish_methods(cell(code, "B", 1), **p).snapshot
        assert counts["assemble_notebook", "Worker"] == 1
        assert counts["build_container", view.layout.text] == 1
        assert cost(old.modules[0], counts, p["target"].sent) == (0, 0, 0, 0, 0)


def test_replacing_temporary_keeps_project_cost_zero(tmp_path, monkeypatch):
    _add_metadata(tmp_path, "Расчёты")
    service, p = worker(tmp_path), ports()
    project = module("Расчёты", METHOD.replace("7", "ПробныеСкидки.F()"))
    first = service.load_modules((project, TemporaryModule("ПробныеСкидки", METHOD)), **p).snapshot
    counts = observe(monkeypatch)
    p["target"].sent.clear()
    service.load_modules((TemporaryModule("ПробныеСкидки", METHOD.replace("7", "12")),), **p)
    selected = next(m for m in first.modules if m.name == "Расчёты")
    assert cost(selected, counts, p["target"].sent) == (0, 0, 0, 0, 0)


def test_loading_saved_experiment_reuses_code_and_preserves_held_root(tmp_path, monkeypatch):
    _add_metadata(tmp_path, "Расчёты")
    service, peer = worker(tmp_path), RootPeer()
    p = ports(TargetAdapter(uuid4(), peer))
    caller = module("Расчёты", METHOD.replace("7", "Проба.F()"))
    first = service.load_modules((caller, TemporaryModule("Проба", METHOD)), **p)
    assert first.status == "confirmed"
    pin = service.retain()
    old_root = peer.active
    info = _add_metadata(tmp_path, "Проба")
    path = info.parent / "Проба" / "Ext" / "Module.bsl"
    path.parent.mkdir(parents=True)
    path.write_bytes(METHOD.encode("utf-8-sig"))

    calls = observe(monkeypatch)
    peer.sent.clear()
    result = service.load_path(str(path), **p)
    assert result.status == "confirmed"
    assert not calls and not peer.sent
    assert result.snapshot.generation.number == 2
    assert result.snapshot.generation.manifest_id != pin.snapshot.generation.manifest_id
    assert result.snapshot.generation.registrations == pin.snapshot.generation.registrations
    old = next(m for m in pin.snapshot.modules if m.name == "Проба")
    new = next(m for m in result.snapshot.modules if m.name == "Проба")
    assert old.origin == ModuleOrigin.TEMPORARY
    assert new.origin == ModuleOrigin.PROJECT
    assert new.compiled.source.ref.revision > old.compiled.source.ref.revision
    assert peer.retained[pin.snapshot.generation.root_key] is old_root
    assert peer.active["Modules"]["Проба"] is not old_root["Modules"]["Проба"]
    edge, = result.snapshot.generation.composition.wiring
    for root in (old_root, peer.active):
        assert root["Modules"]["Расчёты"][edge.field] is root["Modules"]["Проба"]
