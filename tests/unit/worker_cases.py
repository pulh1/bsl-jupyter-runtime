"""Synthetic source revisions for Worker tests."""

from onec_runtime.bsl.source.artifacts import (
    OriginalSource,
    SourceRef,
    SourceUnitKind,
    source_sha256,
)


def module(name: str, text: str, revision: int = 1) -> OriginalSource:
    ref = SourceRef(SourceUnitKind.MODULE, name, revision, source_sha256(text))
    return OriginalSource(ref, text)
