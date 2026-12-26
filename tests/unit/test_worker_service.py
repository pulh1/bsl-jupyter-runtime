from uuid import uuid4

import pytest

from worker_cases import module
from worker_cell_cases import cell
from worker_target import Points, Target
from worker_target_cases import Debugger, RootPeer
from onec_runtime.application.worker.inputs import RevisionSource, TemporaryModule
from onec_runtime.infrastructure.worker.binding import WorkerBinding
from onec_runtime.bsl.module_catalog import SessionCommonModuleCatalog
from onec_runtime.domain.worker.catalog import CatalogError
from onec_runtime.domain.worker.composition import ModuleOrigin
from onec_runtime.infrastructure.worker.epf import EpfPacker
from onec_runtime.infrastructure.worker.metadata import ProjectMetadata
from onec_runtime.infrastructure.worker.notebook import notebook_header
from onec_runtime.worker_models import WorkerGenerationHandle, WorkerModuleUnit

METHOD = "Функция F() Экспорт\nВозврат 7;\nКонецФункции"


class Command:
    def __init__(self, peer=None, points=None):
        self.points = points or Points(Target())
        self.debugger = Debugger(peer or RootPeer())
        self.evaluate_service = self.debugger.evaluate
        self.active = True

    def require_valid(self):
        if not self.active:
            raise RuntimeError("expired")

    def resolve(self, access):
        if access is not self:
            raise RuntimeError("foreign")
        self.require_valid()
        return self


def placement(owner, root=None):
    revisions = RevisionSource()
    project = None
    if root:
        project = ProjectMetadata(SessionCommonModuleCatalog(root, profile="server"), revisions)
    return WorkerBinding(
        owner, uuid4(), metadata=project, revisions=revisions,
        packer=EpfPacker(), header=notebook_header(),
    )


def worker(root=None, *, peer=None, points=None):
    command = Command(peer, points)
    return placement(command, root).for_command(command)


def test_methods_need_only_declarations():
    peer, points = RootPeer(), Points(Target())
    service = worker(peer=peer, points=points)
    bindings = cell("А = 11;\n" + METHOD, "A", 1)
    outcome = service.publish_methods(bindings)
    assert outcome.status == "confirmed"
    assert service.snapshot().bindings is bindings or service.snapshot().bindings == bindings
    assert points.policy == "strict"
    assert service.publish_methods(()).status == "unchanged"
    assert len(peer.roots) == 1


def test_two_inputs_share_catalog():
    peer = RootPeer()
    service = worker(peer=peer)
    service.publish_methods(cell(METHOD, "A", 1))
    m = TemporaryModule("Б", METHOD)
    handle = service.load_modules((m,)).handle
    assert isinstance(handle, WorkerGenerationHandle)
    assert handle.generation == 2
    service.load_modules((TemporaryModule("А", METHOD.replace("7", "Б.F()")),))
    service.publish_methods(cell(METHOD.replace("7", "9"), "B", 2))
    current = service.snapshot()
    assert current.generation.number == 4
    assert len(current.modules) == 2 and current.bindings[0].source.ref.unit_id == "B"
    with pytest.raises(CatalogError):
        service.release_handle(handle)


def test_first_module_without_notebook():
    peer = RootPeer()
    service = worker(peer=peer)
    result = service.load_modules((TemporaryModule("А", METHOD),))
    assert result.snapshot.layout is None
    assert list(peer.active["Modules"]) == ["А"]
    assert service.release_handle(result.handle).status == "confirmed"
    assert service.snapshot() is result.snapshot


def test_project_input_requires_metadata():
    peer = RootPeer()
    service = worker(peer=peer)
    unit = WorkerModuleUnit(module("М", METHOD))
    for result in (service.load_modules((unit,)), service.load_path("Module.bsl")):
        assert result.status == "rejected" and result.attempt_id is None
    assert not peer.sent


def test_bad_module_diagnostic_uses_requested_source():
    peer = RootPeer()
    service = worker(peer=peer)
    service.load_modules((TemporaryModule("М", METHOD),))
    old = service.snapshot()
    result = service.load_modules((TemporaryModule("М", "Функция F("),))
    assert result.status == "rejected" and result.attempt_id is None
    assert result.diagnostic.source_ref.revision == 2
    assert service.snapshot() is old


@pytest.mark.parametrize("name", ["Worker", "__OnecWorkerRetainedRoots",
                                  "RuntimeWorkerActiveGeneration", "__Jupyter1C_Переменные"])
def test_internal_names_are_not_module_inputs(name):
    assert worker().load_modules((TemporaryModule(name, METHOD),)).status == "rejected"


@pytest.mark.parametrize("policy", ["release", "bogus"])
def test_invalid_reload_policy_is_rejected_before_initialization(policy):
    peer = RootPeer()
    service = worker(peer=peer)
    result = service.load_modules((TemporaryModule("М", METHOD),), policy=policy)
    assert result.status == "rejected" and result.attempt_id is None
    assert not peer.sent


def test_new_project_name_requires_explicit_replacement_of_temporary_module(tmp_path):
    from test_bsl_module_catalog_lazy import _add_metadata

    _add_metadata(tmp_path, "А")
    peer = RootPeer()
    service = worker(tmp_path, peer=peer)
    first = service.load_modules((TemporaryModule("Проба", METHOD),))
    assert first.status == "confirmed"
    _add_metadata(tmp_path, "Проба")
    result = service.load_modules((module("А", METHOD.replace("7", "Проба.F()")),))
    assert result.status == "rejected" and result.attempt_id is None
    assert service.snapshot() is first.snapshot
    assert len(peer.roots) == 1

    saved = WorkerModuleUnit(module("Проба", METHOD.replace("7", "8"), 2))
    updated = service.load_modules((saved,))
    assert updated.status == "confirmed"
    selected, = updated.snapshot.modules
    assert selected.origin == ModuleOrigin.PROJECT
    assert selected.compiled.source == saved.source

    reverse = service.load_modules((TemporaryModule("Проба", METHOD),))
    assert reverse.status == "rejected" and reverse.attempt_id is None
    assert service.snapshot() is updated.snapshot
