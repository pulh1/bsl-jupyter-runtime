"""Deterministic, verified Worker EPFs for a fixed template and format."""

from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid5

from onec_runtime.application.worker.artifacts import PackedEpf
from onec_runtime.epf_container import (
    EpfContainerError,
    build_container,
    raw_deflate,
    raw_inflate,
    read_container,
)
from onec_runtime.worker_epf_template import (
    WORKER_COPYINFO,
    WORKER_FILE_UUID,
    WORKER_METADATA,
    WORKER_MODULE_INFO,
    WORKER_MODULE_STREAM,
    WORKER_ROOT,
    WORKER_STREAM_NAMES,
    WORKER_VERSION,
)

_VERSION_NAMESPACE = UUID("42ff273a-cb53-4fd5-a844-34b27d69edb0")


def _encode(text: str) -> bytes:
    return text.replace("\n", "\r\n").encode("utf-8-sig")


def _versions(text: str) -> bytes:
    digest = sha256(text.encode("utf-8")).hexdigest()
    names = ("", *WORKER_STREAM_NAMES)
    items = ["1", str(len(names))]
    for name in names:
        items.extend((f'"{name}"', str(uuid5(_VERSION_NAMESPACE, f"{digest}:{name}"))))
    return _encode("{" + ",".join(items) + "}")


def _metadata(template: str) -> dict[str, bytes]:
    return {
        WORKER_FILE_UUID: _encode(template),
        "copyinfo": _encode(WORKER_COPYINFO),
        "root": _encode(WORKER_ROOT),
        "version": _encode(WORKER_VERSION),
    }


def read_worker_source(
    payload_or_path: bytes | Path, *, template: str = WORKER_METADATA
) -> str:
    """Read a Worker EPF, including the stream versions bound to its logical text."""
    payload = (
        payload_or_path if isinstance(payload_or_path, bytes) else payload_or_path.read_bytes()
    )
    streams = read_container(payload)
    if tuple(streams) != WORKER_STREAM_NAMES:
        raise EpfContainerError("EPF is not the supported runtime Worker")
    for name, expected in _metadata(template).items():
        if raw_inflate(streams[name]) != expected:
            raise EpfContainerError("Worker metadata is invalid")
    module = read_container(raw_inflate(streams[WORKER_MODULE_STREAM]))
    if tuple(module) != ("info", "text") or module["info"] != _encode(WORKER_MODULE_INFO):
        raise EpfContainerError("Worker object module container is invalid")
    try:
        text = module["text"].decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError as error:
        raise EpfContainerError("Worker object module is not UTF-8") from error
    if raw_inflate(streams["versions"]) != _versions(text):
        raise EpfContainerError("Worker stream versions do not match the object module")
    return text


@dataclass(frozen=True, slots=True, eq=False)
class EpfPacker:
    """Cache only verified bytes. A session keeps one packer per template."""

    template: str = field(default=WORKER_METADATA, repr=False)
    _cache: dict[str, PackedEpf] = field(default_factory=dict, init=False, repr=False)

    def pack(self, text: str) -> PackedEpf:
        cached = self._cache.get(text)
        if cached is not None:
            return cached
        streams = _metadata(self.template)
        streams[WORKER_MODULE_STREAM] = build_container(
            {"info": _encode(WORKER_MODULE_INFO), "text": _encode(text)}
        )
        streams["versions"] = _versions(text)
        payload = build_container({name: raw_deflate(data) for name, data in streams.items()})
        if read_worker_source(payload, template=self.template) != text:
            raise EpfContainerError("Generated Worker failed source self-verification")
        packed = PackedEpf(payload, sha256(payload).hexdigest())
        self._cache[text] = packed
        return packed
