"""Identity and exact text of an original BSL source revision."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from hashlib import sha256

from .coordinates import _require_int, _require_str


class SourceUnitKind(StrEnum):
    NOTEBOOK_CELL = "notebook_cell"
    MODULE = "module"
    TEST_MODULE = "test_module"


def source_sha256(text: str) -> str:
    _require_str(text, "text")
    return sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class SourceRef:
    """Identify one source revision without retaining its text.

    `kind` distinguishes cells and modules. The owner assigns `unit_id`
    to the logical source and `revision` to a version of it. `source_sha256`
    covers the exact UTF-8 text, including its original line endings.
    """

    kind: SourceUnitKind
    unit_id: str = field(repr=False)
    revision: int
    source_sha256: str

    def __post_init__(self) -> None:
        if type(self.kind) is not SourceUnitKind:
            raise ValueError("kind must be a SourceUnitKind")
        _require_str(self.unit_id, "unit_id", nonempty=True)
        _require_int(self.revision, "revision")
        if self.revision < 0:
            raise ValueError("revision must be nonnegative")
        if type(self.source_sha256) is not str or not re.fullmatch(r"[0-9a-f]{64}", self.source_sha256):
            raise ValueError("source_sha256 must be a lowercase hexadecimal SHA-256 string")


@dataclass(frozen=True, slots=True)
class OriginalSource:
    """Pair a verified `ref` with the unmodified `text` used for author offsets."""

    ref: SourceRef
    text: str = field(repr=False)

    def __post_init__(self) -> None:
        if type(self.ref) is not SourceRef:
            raise ValueError("original source requires a SourceRef")
        if source_sha256(self.text) != self.ref.source_sha256:
            raise ValueError("original source digest does not match its reference")
