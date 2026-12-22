"""Emit one common module and its direct map to the original revision."""

from __future__ import annotations

import re
from collections.abc import Iterator
from hashlib import sha256
from itertools import groupby
from operator import itemgetter

from onec_runtime.bsl.compilation.module.compiled_module import (
    CompiledModule,
    Dependency,
    ModuleDiagnostic,
    ModuleInfo,
)
from onec_runtime.bsl.compilation.module.semantics import ResolvedModule, resolve_names
from onec_runtime.bsl.compilation.module.syntax import ModuleSyntax
from onec_runtime.bsl.source.coordinates import LineIndex, SourceSpan
from onec_runtime.bsl.source.mapping import MappedSource, SourceTransformBuilder

_CR = re.compile(r"\r\n?")


def dependency_export_name(canonical_name: str) -> str:
    digest = sha256(canonical_name.casefold().encode("utf-8")).hexdigest()[:12]
    return f"__OnecDependency_{digest}"


def _insertions(
    resolved: ResolvedModule, fields: dict[str, str],
) -> Iterator[tuple[int, str, SourceSpan]]:
    """Yield lines in emission order. All offsets and anchors refer to author text."""
    for dependency in resolved.dependencies:
        yield 0, f"Перем {fields[dependency.name]} Экспорт;", dependency.span
    for local in resolved.implicit:
        yield 0, f"Перем {local.name};", local.span
    for method in resolved.methods:
        bindings = method.bindings
        for binding in (*bindings.implicit, *bindings.dependencies):
            yield method.syntax.declaration_offset, f"Перем {binding.name};", binding.span
        for dependency in bindings.dependencies:
            assignment = f"{dependency.name} = {fields[dependency.name]};"
            yield method.syntax.initializer_offset, assignment, dependency.span


def _render(
    text: str, insertions: Iterator[tuple[int, str, SourceSpan]],
) -> MappedSource:
    builder = SourceTransformBuilder(text)
    lines = LineIndex(text)

    def copy(start: int, end: int) -> None:
        for match in _CR.finditer(text, start, end):
            builder.copy(SourceSpan(start, match.start()))
            builder.derive("\n", SourceSpan(match.start(), match.end()))
            start = match.end()
        builder.copy(SourceSpan(start, end))

    cursor = 0
    for offset, block in groupby(insertions, key=itemgetter(0)):
        copy(cursor, offset)
        line, _ = lines.offset_to_line_column(offset)
        prefix = text[lines.line_range(line).start:offset]
        indent = prefix[:len(prefix) - len(prefix.lstrip(" \t"))]
        newline = "\n" + indent
        leading = newline if prefix.strip() else ""
        trailing = "" if text[offset] in "\r\n" else newline
        # A declaration and an assignment may share a single insertion point.
        # Keep each synthetic line attached to its own first use.
        statements = tuple(block)
        for index, (_, statement, anchor) in enumerate(statements):
            before = leading if index == 0 else newline
            after = trailing if index == len(statements) - 1 else ""
            builder.synthetic(before + statement + after, anchor)
        cursor = offset
    copy(cursor, len(text))
    return builder.finish()


def compile_module(
    syntax: ModuleSyntax, available: tuple[ModuleInfo, ...],
) -> CompiledModule | ModuleDiagnostic:
    resolved = resolve_names(syntax, available)
    if isinstance(resolved, ModuleDiagnostic):
        return resolved

    author = dict(syntax.identifiers)
    generated: set[str] = set()
    fields: dict[str, str] = {}
    for dependency in resolved.dependencies:
        field = dependency_export_name(dependency.name)
        key = field.casefold()
        if key in author or key in generated:
            return ModuleDiagnostic(
                "ambiguous_module_dependency", syntax.source.ref, author.get(key, dependency.span),
            )
        generated.add(key)
        fields[dependency.name] = field

    return CompiledModule(
        source=syntax.source,
        executable=_render(syntax.source.text, _insertions(resolved, fields)),
        exports=tuple(method.info.name for method in syntax.methods if method.exported),
        dependencies=tuple(Dependency(name, field) for name, field in fields.items()),
    )
