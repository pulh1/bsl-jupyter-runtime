"""Opt-in qualification of generation publication on a real disposable target.

For an authorized run set ONEC_RUN_WORKER_UNIVERSE_INTEGRATION=1 and supply
the harness as a pytest plugin with `-p <provider>`. Its function-scoped
worker_generation_access fixture yields a resolved WorkerAccess with a real
debugger port and points, bound to a fresh stopped service context for this test.
It must supply a command with no running Worker frame and no active breakpoints.

The provider owns the existing Worker universe platform preflight, fresh
temporary infobase, product extension, JupyterBslTestFixture and teardown.
It must keep evidence outside the checkout, including on a failed assertion.
Incompatible prerequisites must be reported as such by the provider. No
provider or no opt-in means a skip. No client session is opened by these tests.
"""

from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

import pytest

from onec_runtime.application.worker.inputs import RevisionSource, TemporaryModule
from onec_runtime.application.debugger.models import Completed, EvalOptions, Scalar
from onec_runtime.infrastructure.worker.binding import WorkerAccess, WorkerBinding
from onec_runtime.bsl.module_catalog import SessionCommonModuleCatalog
from onec_runtime.infrastructure.worker.epf import EpfPacker
from onec_runtime.infrastructure.worker.literals import bsl_string_literal as literal
from onec_runtime.infrastructure.worker.metadata import ProjectMetadata
from onec_runtime.infrastructure.worker.notebook import notebook_header
from onec_runtime.infrastructure.worker.stage import service_expression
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
def access(request: pytest.FixtureRequest) -> WorkerAccess:
    try:
        return request.getfixturevalue("worker_generation_access")
    except pytest.FixtureLookupError as error:
        if error.argname != "worker_generation_access":
            raise
        pytest.skip("requires a disposable 1C provider fixture worker_generation_access")


class _LiveWorker:
    """Count actual evaluation calls without replacing the live debugger or its traffic."""

    def __init__(self, access: WorkerAccess, project: Path | None = None):
        self._access = access
        self.frame = access.frame
        self.points = access.points
        self.debugger = self
        self.mutations = 0
        revisions = RevisionSource()
        self.metadata = None
        if project:
            catalog = SessionCommonModuleCatalog(project, profile="server")
            self.metadata = ProjectMetadata(catalog, revisions)
        binding = WorkerBinding(
            self, uuid4(), metadata=self.metadata, revisions=revisions, packer=EpfPacker(),
            header=notebook_header(),
        )
        self.service = binding.for_command(access)

    def resolve(self, access):
        assert access is self._access
        self.require_valid()
        return self

    def require_valid(self):
        self._access.require_valid()

    def evaluate(self, frame, expression, options):
        self.mutations += 1
        return self._access.debugger.evaluate(frame, expression, options)

    def probe(self, instruction: str) -> str:
        self.require_valid()
        reply = self._access.debugger.evaluate(self.frame, service_expression(instruction), EvalOptions())
        match reply.result:
            case Completed(Scalar(value)):
                return value.value_string or value.presentation
            case _:
                pytest.fail("1C observation returned no text", pytrace=False)

    def expect(self, instruction: str, expected: str) -> None:
        if self.probe(instruction) != expected:
            pytest.fail("unexpected Worker observation", pytrace=False)

    def load(self, *sources):
        return self.service.load_modules(sources)

    def publish(self, *sources):
        outcome = self.load(*sources)
        assert outcome.status == "confirmed"
        return outcome.snapshot.generation

    def release(self, pin):
        outcome = self.service.release(pin)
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


def test_retained_worker_roots_without_running_frame_live(access) -> None:
    worker = _LiveWorker(access)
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


def test_internal_function_and_common_module_name_live(access) -> None:
    worker = _LiveWorker(access)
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


def test_new_project_and_temporary_modules_live(access, tmp_path: Path) -> None:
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
    worker = _LiveWorker(access, tmp_path)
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
