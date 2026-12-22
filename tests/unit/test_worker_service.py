from uuid import uuid4

import pytest

from worker_cases import module
from worker_cell_cases import cell
from worker_target import Points, Target
from onec_runtime.application.worker.inputs import RevisionSource, TemporaryModule
from onec_runtime.application.worker.service import WorkerService
from onec_runtime.bsl.module_catalog import SessionCommonModuleCatalog
from onec_runtime.domain.worker.catalog import CatalogError
from onec_runtime.domain.worker.composition import ModuleOrigin
from onec_runtime.infrastructure.worker.epf import EpfPacker
from onec_runtime.infrastructure.worker.metadata import ProjectMetadata
from onec_runtime.infrastructure.worker.notebook import notebook_header
from onec_runtime.worker_models import WorkerGenerationHandle, WorkerModuleUnit

METHOD = "Функция F() Экспорт\nВозврат 7;\nКонецФункции"


def worker(root=None):
    revisions = RevisionSource()
    project = None
    if root:
        project = ProjectMetadata(SessionCommonModuleCatalog(root, profile="server"), revisions)
    return WorkerService(uuid4(), project, revisions, EpfPacker(), notebook_header())


def ports(target=None):
    target = target or Target()
    return dict(target=target, points=Points(target if isinstance(target, Target) else Target()))


def test_methods_need_only_declarations():
    service = worker()
    bindings = cell("А = 11;\n" + METHOD, "A", 1)
    p = ports()
    outcome = service.publish_methods(bindings, **p)
    assert outcome.status == "confirmed"
    assert service.snapshot().bindings is bindings or service.snapshot().bindings == bindings
    assert p["points"].policy == "strict"
    assert service.publish_methods((), **p).status == "unchanged"
    assert p["target"].events.count("swap_root") == 1


def test_two_inputs_share_catalog():
    service, p = worker(), ports()
    service.publish_methods(cell(METHOD, "A", 1), **p)
    m = TemporaryModule("Б", METHOD)
    handle = service.load_modules((m,), **p).handle
    assert isinstance(handle, WorkerGenerationHandle)
    assert handle.generation == 2
    service.load_modules((TemporaryModule("А", METHOD.replace("7", "Б.F()")),), **p)
    service.publish_methods(cell(METHOD.replace("7", "9"), "B", 2), **p)
    current = service.snapshot()
    assert current.generation.number == 4
    assert len(current.modules) == 2 and current.bindings[0].source.ref.unit_id == "B"
    with pytest.raises(CatalogError):
        service.release_handle(handle, **p)


def test_first_module_without_notebook():
    service = worker()
    p = ports()
    result = service.load_modules((TemporaryModule("А", METHOD),), **p)
    assert result.snapshot.layout is None
    assert list(p["target"].active.modules) == ["А"]
    assert service.release_handle(result.handle, **p).status == "confirmed"
    assert service.snapshot() is result.snapshot


def test_project_input_requires_metadata():
    service, p = worker(), ports()
    unit = WorkerModuleUnit(module("М", METHOD))
    for result in (service.load_modules((unit,), **p), service.load_path("Module.bsl", **p)):
        assert result.status == "rejected" and result.attempt_id is None
    assert p["target"].events == []


def test_bad_module_diagnostic_uses_requested_source():
    service, p = worker(), ports()
    service.load_modules((TemporaryModule("М", METHOD),), **p)
    old = service.snapshot()
    result = service.load_modules((TemporaryModule("М", "Функция F("),), **p)
    assert result.status == "rejected" and result.attempt_id is None
    assert result.diagnostic.source_ref.revision == 2
    assert service.snapshot() is old


@pytest.mark.parametrize("name", ["Worker", "__OnecWorkerRetainedRoots",
                                  "RuntimeWorkerActiveGeneration", "__Jupyter1C_Переменные"])
def test_internal_names_are_not_module_inputs(name):
    assert worker().load_modules((TemporaryModule(name, METHOD),), **ports()).status == "rejected"


@pytest.mark.parametrize("policy", ["release", "bogus"])
def test_invalid_reload_policy_is_rejected_before_initialization(policy):
    service, p = worker(), ports()
    result = service.load_modules((TemporaryModule("М", METHOD),), policy=policy, **p)
    assert result.status == "rejected" and result.attempt_id is None
    assert p["target"].events == []


def test_new_project_name_requires_explicit_replacement_of_temporary_module(tmp_path):
    from test_bsl_module_catalog_lazy import _add_metadata

    _add_metadata(tmp_path, "А")
    service, p = worker(tmp_path), ports()
    first = service.load_modules((TemporaryModule("Проба", METHOD),), **p)
    assert first.status == "confirmed"
    _add_metadata(tmp_path, "Проба")
    result = service.load_modules((module("А", METHOD.replace("7", "Проба.F()")),), **p)
    assert result.status == "rejected" and result.attempt_id is None
    assert service.snapshot() is first.snapshot
    assert p["target"].events.count("swap_root") == 1

    saved = WorkerModuleUnit(module("Проба", METHOD.replace("7", "8"), 2))
    updated = service.load_modules((saved,), **p)
    assert updated.status == "confirmed"
    selected, = updated.snapshot.modules
    assert selected.origin == ModuleOrigin.PROJECT
    assert selected.compiled.source == saved.source

    reverse = service.load_modules((TemporaryModule("Проба", METHOD),), **p)
    assert reverse.status == "rejected" and reverse.attempt_id is None
    assert service.snapshot() is updated.snapshot
