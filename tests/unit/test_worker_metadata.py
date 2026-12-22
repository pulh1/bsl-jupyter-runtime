from dataclasses import replace
from uuid import uuid4

import pytest

from onec_runtime.application.worker.inputs import PreparationError, RevisionSource
from onec_runtime.bsl.module_catalog import SessionCommonModuleCatalog
from onec_runtime.domain.worker.catalog import WorkerCatalog, CatalogError
from onec_runtime.infrastructure.worker.metadata import ProjectMetadata
from test_bsl_module_catalog import add_edt_metadata
from test_bsl_module_catalog_lazy import _add_metadata


def adapter(root):
    return ProjectMetadata(SessionCommonModuleCatalog(root, profile="server"), RevisionSource())


@pytest.mark.parametrize("edt", [True, False])
def test_project_before_database_update(tmp_path, edt):
    if edt:
        info = add_edt_metadata(tmp_path, "Новый")
        path = info.parent / "Module.bsl"
    else:
        info = _add_metadata(tmp_path, "Новый")
        path = info.parent / "Новый" / "Ext" / "Module.bsl"
        path.parent.mkdir(parents=True)
    path.write_bytes("Процедура Тест() Экспорт\r\nКонецПроцедуры".encode("utf-8-sig"))
    metadata = adapter(tmp_path)
    source = metadata.read(str(path))
    assert source.ref.unit_id == "Новый" and "\r\n" in source.text
    assert metadata.resolve((), ("Новый",), ()).modules[0].name == "Новый"
    info.unlink()
    with pytest.raises(PreparationError):
        metadata.resolve((), ("Новый",), ())
    with pytest.raises(PreparationError):
        metadata.read(str(path))


def test_cannot_take_filtered_or_corrupt_name(tmp_path):
    _add_metadata(tmp_path, "Клиент", server=False, client=True)
    _add_metadata(tmp_path, "Общий", global_module=True)
    info = _add_metadata(tmp_path, "Есть")
    metadata = adapter(tmp_path)
    old = metadata.resolve(("Клиент", "Общий", "Есть"), (), ("Проба",))
    assert [m.name for m in old.modules] == ["Есть"]
    for name in ("Клиент", "Общий", "Есть"):
        with pytest.raises(PreparationError):
            metadata.resolve((), (), (name,))
    _add_metadata(tmp_path, "Проба")
    with pytest.raises(PreparationError):
        metadata.resolve((), (), ("проба",))
    info.write_text("<broken", encoding="utf-8")
    with pytest.raises(PreparationError):
        metadata.resolve((), ("Есть",), ())
    # The next observation is scoped to its own request.
    assert metadata.resolve((), ("Проба",), ()).revision > old.revision


def test_metadata_compatibility(tmp_path):
    _add_metadata(tmp_path, "А")
    _add_metadata(tmp_path, "Б")
    project = adapter(tmp_path)
    current = project.resolve((), ("А",), ())
    expanded = project.resolve((), ("Б",), ())
    catalog = WorkerCatalog(uuid4())
    catalog.accept_metadata(current)
    catalog.accept_metadata(expanded)
    catalog.accept_metadata(expanded)
    for wrong in (current, replace(expanded, profile="other"),
                  replace(expanded, modules=()),
                  replace(expanded, revision=expanded.revision + 1, modules=current.modules)):
        with pytest.raises(CatalogError):
            catalog.accept_metadata(wrong)
    _add_metadata(tmp_path, "А", client=True)
    with pytest.raises(CatalogError):
        catalog.accept_metadata(project.resolve((), ("А",), ()))
