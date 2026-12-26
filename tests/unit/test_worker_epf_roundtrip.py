from hashlib import sha256
from uuid import uuid4

import pytest
from worker_cell_cases import cell

from onec_runtime.application.worker.artifacts import build_artifacts
from onec_runtime.bsl.compilation.assembly.layout import assemble_notebook
from onec_runtime.bsl.source.coordinates import SourceSpan
from onec_runtime.domain.worker.catalog import WorkerCatalog
from onec_runtime.domain.worker.composition import ModuleOrigin, SelectedModule
from onec_runtime.domain.worker.generation import PreparedGeneration
from onec_runtime.epf_container import (
    EpfContainerError,
    build_container,
    raw_deflate,
    raw_inflate,
    read_container,
)
from onec_runtime.infrastructure.worker import epf
from onec_runtime.infrastructure.worker.epf import EpfPacker, read_worker_source
from onec_runtime.infrastructure.worker.notebook import notebook_header
from onec_runtime.worker_epf import build_worker_epf
from onec_runtime.worker_epf_template import WORKER_METADATA, WORKER_MODULE_STREAM


@pytest.mark.parametrize("newline", ["\n", "\r", "\r\n"])
def test_epf_roundtrip(newline):
    text = newline.join(['Функция F()', '', 'Возврат "✨🍒";', 'КонецФункции'])
    methods = cell(text, "A", 1) + cell("Процедура Я() КонецПроцедуры", "B", 2)
    layout = assemble_notebook(methods, notebook_header(), "\n")
    packed = EpfPacker().pack(layout.text)
    recovered = read_worker_source(packed.payload)
    assert recovered == layout.text
    assert packed.sha256 == sha256(packed.payload).hexdigest()
    for slot in layout.placements:
        assert recovered[slot.start:slot.span.end] == slot.method.executable.text


def test_toolchain_writes_same_payload_for_external_source(tmp_path):
    text = "Процедура Я()\nКонецПроцедуры\n\n"
    output = build_worker_epf(text.replace("\n", "\r\n"), tmp_path / "Worker.epf")
    assert output.read_bytes() == EpfPacker().pack(text).payload
    assert read_worker_source(output) == text


def test_corrupt_container():
    payload = EpfPacker().pack("Процедура Я() КонецПроцедуры").payload
    with pytest.raises(EpfContainerError):
        read_worker_source(payload[:-1])
    streams = read_container(payload)
    streams["root"] = raw_deflate(b"invalid")
    with pytest.raises(EpfContainerError):
        read_worker_source(build_container(streams))


@pytest.mark.parametrize("corrupt", [b"\xff", b"X=2;"])
def test_corrupt_module_with_same_stream_names(corrupt):
    streams = read_container(EpfPacker().pack("X=1;").payload)
    module = read_container(raw_inflate(streams[WORKER_MODULE_STREAM]))
    module["text"] = corrupt
    streams[WORKER_MODULE_STREAM] = raw_deflate(build_container(module))
    with pytest.raises(EpfContainerError):
        read_worker_source(build_container(streams))


def test_exact_text_cache_is_local_to_one_template():
    packer = EpfPacker()
    first = packer.pack("X=1;")
    assert packer.pack("X=1;") is first
    assert packer.pack("X=1;\n").payload != first.payload
    template = WORKER_METADATA.replace("Runtime Worker", "Test Worker")
    second = EpfPacker(template=template).pack("X=1;")
    assert second.payload != first.payload
    assert read_worker_source(second.payload, template=template) == "X=1;"


def test_same_module_text_reuses_bytes_and_binds_new_revision(monkeypatch):
    from worker_cases import compiled_module

    source = "Функция Сумма() Экспорт\r\nВозврат М.Ставка() + 7;\rКонецФункции"
    catalog, packer = WorkerCatalog(), EpfPacker()
    original = catalog.snapshot()
    module = SelectedModule(compiled_module("М", source, 3), ModuleOrigin.PROJECT)
    chosen = catalog.plan_modules(original, (module,))
    first = build_artifacts(original, chosen, packer, notebook_header())
    assert first.layout is None
    previous, = first.modules
    assert previous.name == "М"
    assert read_worker_source(previous.packed.payload) == previous.text
    attempt = uuid4()
    catalog.begin(attempt, original.version)
    catalog.propose(attempt, PreparedGeneration(chosen, first.layout, "G1", "manifest", ()))
    catalog.confirm(attempt)
    before = catalog.finish(attempt)

    def unexpected_pack(*args):
        pytest.fail("identical text should reuse verified bytes")

    monkeypatch.setattr(epf, "build_container", unexpected_pack)
    edited = SelectedModule(compiled_module("М", source, 4), ModuleOrigin.PROJECT)
    updated = catalog.plan_modules(before, (edited,))
    current, = build_artifacts(before, updated, packer, notebook_header()).modules
    assert current.packed is previous.packed
    assert previous.source is module.compiled.source
    assert current.source is edited.compiled.source
    for candidate in (previous, current):
        start = candidate.text.index("7;")
        hit, = candidate.source_map.project(SourceSpan(start, start + 1))
        assert hit.origin == SourceSpan(source.index("7"), source.index("7") + 1)
