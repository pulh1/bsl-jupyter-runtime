"""File entry point used by the Worker build toolchain."""

from pathlib import Path
from tempfile import NamedTemporaryFile

from onec_runtime.infrastructure.worker.epf import EpfPacker, read_worker_source

__all__ = ["build_worker_epf", "read_worker_source"]


def build_worker_epf(source: str, output_path: Path) -> Path:
    """Normalize an external source file and atomically replace the output."""
    if not source.strip():
        raise ValueError("Worker source is empty")
    if "\x00" in source:
        raise ValueError("Worker source contains a NUL character")
    text = source.replace("\r\n", "\n").replace("\r", "\n")
    packed = EpfPacker().pack(text)
    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="wb",
            dir=output_path.parent,
            prefix=f".{output_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(packed.payload)
        temporary.replace(output_path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return output_path
