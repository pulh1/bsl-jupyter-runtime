"""Synthetic source revisions for Worker tests."""

from onec_runtime.bsl.compilation.module.compiled_module import CompiledModule, ModuleInfo
from onec_runtime.bsl.compilation.module.emission import compile_module
from onec_runtime.bsl.compilation.module.syntax import parse_module
from onec_runtime.bsl.source.artifacts import (
    OriginalSource,
    SourceRef,
    SourceUnitKind,
    source_sha256,
)


def module(name: str, text: str, revision: int = 1) -> OriginalSource:
    ref = SourceRef(SourceUnitKind.MODULE, name, revision, source_sha256(text))
    return OriginalSource(ref, text)


def compiled_module(
    name: str, text: str, revision: int = 1, *, available: tuple[str, ...] = (),
) -> CompiledModule:
    syntax = parse_module(module(name, text, revision))
    result = compile_module(syntax, tuple(ModuleInfo(n, "server") for n in (name, *available)))
    assert isinstance(result, CompiledModule), result
    return result
