"""Opt-in qualification of generation publication on a real disposable target.

For an authorized run set ONEC_RUN_WORKER_UNIVERSE_INTEGRATION=1 and supply
the harness as a pytest plugin with `-p <provider>`. Its function-scoped
`worker_generation_invoke` fixture yields `invoke(instruction: str) -> str`.
Each call executes one BSL instruction block, returns its raw Результат, and
leaves no running Worker frame. Calls share one fresh e1cRuntimeКонтекст.

The provider owns the existing Worker universe platform preflight, fresh
temporary infobase, product extension, JupyterBslTestFixture and teardown.
It must keep evidence outside the checkout, including on a failed assertion.
Incompatible prerequisites must be reported as such by the provider. No
provider or no opt-in means a skip. No client session is opened by these tests.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest

from onec_runtime.application.worker.inputs import RevisionSource, TemporaryModule
from onec_runtime.application.worker.service import WorkerService
from onec_runtime.bsl.module_catalog import SessionCommonModuleCatalog
from onec_runtime.infrastructure.worker.epf import EpfPacker
from onec_runtime.infrastructure.worker.literals import bsl_string_literal as literal
from onec_runtime.infrastructure.worker.metadata import ProjectMetadata
from onec_runtime.infrastructure.worker.notebook import notebook_header
from onec_runtime.infrastructure.worker.target import TargetAdapter
from onec_runtime.worker_models import WorkerModuleUnit

_FLAG = "ONEC_RUN_WORKER_UNIVERSE_INTEGRATION"
_ACTIVE = "e1cRuntimeКонтекст.RuntimeWorkerActiveGeneration"
_RETAINED = "e1cRuntimeКонтекст.__OnecWorkerRetainedRoots"
_EXISTING = "JupyterBslFixtureCalleeServer"
pytestmark = [
    pytest.mark.integration,
    pytest.mark.live_1c,
    pytest.mark.skipif(os.environ.get(_FLAG) != "1", reason=f"requires {_FLAG}=1"),
]


@pytest.fixture
def invoke(request: pytest.FixtureRequest) -> Callable[[str], str]:
    try:
        return request.getfixturevalue("worker_generation_invoke")
    except pytest.FixtureLookupError as error:
        if error.argname != "worker_generation_invoke":
            raise
        pytest.skip("requires a disposable 1C provider fixture worker_generation_invoke")


class _NoBreakpoints:
    def require_available(self):
        pass

    def observe(self, plan, action, outcome):
        pass

    def prepare(self, views, policy):
        return ()

    def install(self, plan):
        pass

    def restore(self, plan):
        pass

    def commit(self, plan):
        pass


class _LiveWorker:
    def __init__(self, invoke: Callable[[str], str], project: Path | None = None):
        self.invoke = invoke
        self.mutations = 0
        self.target = TargetAdapter(uuid4(), self._send)
        self.points = _NoBreakpoints()
        revisions = RevisionSource()
        self.metadata = None
        if project:
            catalog = SessionCommonModuleCatalog(project, profile="server")
            self.metadata = ProjectMetadata(catalog, revisions)
        self.service = WorkerService(
            uuid4(), self.metadata, revisions, EpfPacker(), notebook_header(),
        )

    def _send(self, instruction: str) -> str:
        self.mutations += 1
        return self.invoke(instruction)

    def probe(self, instruction: str) -> str:
        try:
            reply = self.invoke(instruction)
        except Exception:
            pytest.fail("1C observation failed", pytrace=False)
        if not isinstance(reply, str):
            pytest.fail("1C observation returned no text", pytrace=False)
        return reply

    def expect(self, instruction: str, expected: str) -> None:
        if self.probe(instruction) != expected:
            pytest.fail("unexpected Worker observation", pytrace=False)

    def load(self, *sources):
        return self.service.load_modules(
            sources, target=self.target, points=self.points, policy="strict",
        )

    def publish(self, *sources):
        outcome = self.load(*sources)
        assert outcome.status == "confirmed"
        return outcome.snapshot.generation

    def release(self, pin):
        outcome = self.service.release(pin, target=self.target, points=self.points)
        assert outcome.status == "confirmed"


def _stateful(marker: str) -> TemporaryModule:
    return TemporaryModule("Счетчик", f"""
Перем Экземпляр, Метка;
Функция Состояние(Добавка) Экспорт
    Метка = Метка + Добавка;
    Возврат Экземпляр + "|" + Метка;
КонецФункции
Экземпляр = Строка(Новый УникальныйИдентификатор());
Метка = "{marker}";
""")


def _observe(worker: _LiveWorker, root: str, suffix: str, expected: str) -> str:
    value = worker.probe(
        f'Счетчик = {root}.Modules.Получить("Счетчик");\n'
        f'Результат = Счетчик.Состояние({literal(suffix)});'
    )
    identity, _, state = value.partition("|")
    if not identity or state != expected:
        pytest.fail("unexpected Worker instance state", pytrace=False)
    return identity


def test_retained_worker_roots_without_running_frame_live(invoke) -> None:
    worker = _LiveWorker(invoke)
    a, b = _stateful("A"), _stateful("B")
    g1 = worker.publish(a)
    first = _observe(worker, _ACTIVE, "1", "A1")
    g2 = worker.publish(b)
    pins = worker.service.retain(), worker.service.retain()
    second = _observe(worker, _ACTIVE, "2", "B2")
    retained = f"{_RETAINED}.Получить({literal(g2.root_key)})"
    assert worker.mutations == 6  # Each fresh EPF required stage, prepare, swap.

    # G1 had no pin. A second publication of A must use its existing
    # registration, with just prepare and swap reaching the real target.
    before = worker.mutations
    g3 = worker.publish(a)
    assert worker.mutations - before == 2
    if g1.registrations != g3.registrations:
        pytest.fail("the original A registration was lost", pytrace=False)
    if first == _observe(worker, _ACTIVE, "3", "A3"):
        pytest.fail("G3 reused G1's module instance", pytrace=False)
    g4 = worker.publish(b)
    assert (g1.number, g2.number, g3.number, g4.number) == (1, 2, 3, 4)
    fourth = _observe(worker, _ACTIVE, "4", "B4")
    if second == fourth:
        pytest.fail("G4 shares the retained G2 module instance", pytrace=False)
    if second != _observe(worker, retained, "!", "B2!"):
        pytest.fail("G2 changed after publication", pytrace=False)
    worker.release(pins[0])
    if second != _observe(worker, retained, "", "B2!"):
        pytest.fail("G2 changed before its last release", pytrace=False)
    worker.release(pins[1])
    worker.expect(f'Результат = ?({retained} = Неопределено, "gone", "present");', "gone")
    if fourth != _observe(worker, _ACTIVE, "", "B4"):
        pytest.fail("releasing G2 changed G4", pytrace=False)


def _marker(value: str) -> str:
    return f'Функция F() Экспорт\nВозврат "{value}";\nКонецФункции'


def test_internal_function_and_common_module_name_live(invoke) -> None:
    worker = _LiveWorker(invoke)
    worker.publish(
        TemporaryModule("М", _marker("module")),
        TemporaryModule("Другой", _marker("object")),
        TemporaryModule("Вызовы", """
Функция М()
    Возврат Другой;
КонецФункции
Функция Проверить() Экспорт
    Возврат М.F() + "|" + М().F();
КонецФункции
"""),
    )
    worker.expect(
        f'Результат = {_ACTIVE}.Modules.Получить("Вызовы").Проверить();', "module|object",
    )


def test_new_project_and_temporary_modules_live(invoke, tmp_path: Path) -> None:
    modules = tmp_path / "CommonModules"
    module = modules / "NewProjectModule" / "Ext" / "Module.bsl"
    module.parent.mkdir(parents=True)
    metadata = modules / "NewProjectModule.xml"
    metadata.write_text(
        "<MetaDataObject><CommonModule><Properties><Name>NewProjectModule</Name>"
        "<Global>false</Global><Server>true</Server>"
        "<ClientManagedApplication>false</ClientManagedApplication>"
        "<ClientOrdinaryApplication>false</ClientOrdinaryApplication>"
        "</Properties></CommonModule></MetaDataObject>",
        encoding="utf-8",
    )
    module.write_text(
        'Функция F() Экспорт\nВозврат AProbe.F() + "|project";\nКонецФункции',
        encoding="utf-8-sig",
    )
    worker = _LiveWorker(invoke, tmp_path)
    prerequisite = worker.probe(
        'Результат = ?(Метаданные.ОбщиеМодули.Найти("NewProjectModule") = Неопределено '
        f'И Метаданные.ОбщиеМодули.Найти("{_EXISTING}") <> Неопределено, "ready", "wrong");'
    )
    if prerequisite == "wrong":
        pytest.skip("incompatible_prerequisites: unexpected common module metadata on target")
    if prerequisite != "ready":
        pytest.fail("missing 1C metadata preflight response", pytrace=False)

    # AProbe sorts before the conflicting module. Its initializer must run
    # on the first publication and never during preparation of the second.
    key = f'"worker-generation-test", "{uuid4().hex}"'
    marker = f"ХранилищеОбщихНастроек.Загрузить({key})"
    temporary = TemporaryModule(
        "AProbe", _marker("temporary") + f'\nХранилищеОбщихНастроек.Сохранить({key}, "seen");',
    )
    generation = worker.publish(WorkerModuleUnit(worker.metadata.read(str(module))), temporary)
    worker.expect(f"Результат = {marker};", "seen")
    worker.expect(
        f'Результат = {_ACTIVE}.Modules.Получить("NewProjectModule").F();', "temporary|project",
    )
    assert {p for p in modules.rglob("*") if p.is_file()} == {metadata, module}
    missing = f'Результат = ?({marker} = Неопределено, "clear", "set");'
    worker.expect(f"ХранилищеОбщихНастроек.Удалить({key}, ИмяПользователя());\n{missing}", "clear")
    rejected = worker.load(TemporaryModule(_EXISTING, _marker("collision")))
    assert rejected.status == "rejected"
    assert rejected.diagnostic == "prepare_root_rejected"
    worker.expect(missing, "clear")
    worker.expect(f"Результат = {_ACTIVE}.RootKey;", generation.root_key)
    assert worker.service.snapshot().generation is generation
