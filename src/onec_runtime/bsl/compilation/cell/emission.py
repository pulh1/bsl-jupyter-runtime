"""Static BSL output, with edits scheduled in exact author coordinates."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from onec_runtime.bsl.compilation.cell.compiled_cell import (
    BodyTemplate,
    CallPlaceholder,
    FreeRootPlaceholder,
    MethodDecl,
    Placeholder,
)
from onec_runtime.bsl.compilation.cell.semantics import (
    AccessRole,
    AccessRootKind,
    CellAnalysis,
)
from onec_runtime.bsl.compilation.cell.syntax import (
    ParsedCell,
    SyntaxPart,
    children,
    walk_nodes,
)
from onec_runtime.bsl.source.coordinates import Boundary, SourceSpan
from onec_runtime.bsl.source.mapping import SourceTransformBuilder

if TYPE_CHECKING:
    from onec_runtime.bsl.compilation.cell.syntax import Expression
    from onec_runtime.bsl.language import generated_semantic_parser as ast
    from onec_runtime.bsl.language.access import Access

_NS = "__Jupyter1C_Переменные"
_FRAME = "__Jupyter1C_КонтекстОтладки"
_MESSAGE = "__Jupyter1C_Сообщить"
_GLOBAL = "__Jupyter1C_ГлобальныйКонтекст"
_ROOT = "__Jupyter1C_ПолучитьКорень"
_RECEIVER = "__Jupyter1C_ПолучитьПолучатель"


@dataclass(frozen=True, slots=True)
class _Edit:
    extent: SourceSpan
    emit: Callable[[_Renderer], None]


class _Renderer:
    def __init__(self, source: str, *, normalize: bool = False) -> None:
        self.source = source
        self.builder = SourceTransformBuilder(source)
        self.placeholders: list[Placeholder] = []
        self.normalize = normalize

    def copy(self, span: SourceSpan) -> None:
        if not span.length:
            return
        if not self.normalize:
            self.builder.copy(span)
            return
        cursor = span.start
        for match in re.finditer(r"\r\n|\r", self.source[span.start : span.end]):
            start, end = span.start + match.start(), span.start + match.end()
            if cursor < start:
                self.builder.copy(SourceSpan(cursor, start))
            if match.group() == "\r\n":
                self.builder.copy(SourceSpan(start + 1, end))
            else:
                self.builder.derive("\n", SourceSpan(start, end))
            cursor = end
        if cursor < span.end:
            self.builder.copy(SourceSpan(cursor, span.end))

    def placeholder(self, span: SourceSpan, name: str | tuple[str, ...]) -> None:
        start = self.builder.output_length
        self.copy(span)
        output = SourceSpan(start, self.builder.output_length)
        self.placeholders.append(
            CallPlaceholder(path=name, template_span=output)
            if isinstance(name, tuple)
            else FreeRootPlaceholder(name=name, template_span=output)
        )

    def render(self, span: SourceSpan, edits: list[_Edit]) -> None:
        cursor = span.start
        # Empty edits precede replacements and retain scheduling order on ties.
        for edit in sorted(edits, key=lambda e: (e.extent.start, e.extent.end)):
            a, b = edit.extent.start, edit.extent.end
            if a < cursor or b > span.end:
                raise RuntimeError("overlapping static emission edits")
            self.copy(SourceSpan(cursor, a))
            edit.emit(self)
            cursor = b
        self.copy(SourceSpan(cursor, span.end))


def _insert(offset: int, text: str, anchor: SourceSpan | Boundary) -> _Edit:
    return _Edit(
        SourceSpan(offset, offset), lambda out: out.builder.synthetic(text, anchor)
    )


def _replace_synthetic(span: SourceSpan, text: str) -> _Edit:
    return _Edit(span, lambda out: out.builder.synthetic(text, span))


def _slot(span: SourceSpan, name: str | tuple[str, ...]) -> _Edit:
    return _Edit(span, lambda out: out.placeholder(span, name))


def _assignment_edits(
    parsed: ParsedCell, statement: ast.SimpleStatement
) -> list[_Edit]:
    step = cast("ast.AccessStep", statement.Head)
    target = cast("ast.NameRef", step.Head).span
    value = cast("Expression", step.Value).span
    equal = parsed.token_in(SourceSpan(target.end, value.start), "=")
    prefix = SourceSpan(target.start, equal.end)

    def emit(out: _Renderer) -> None:
        out.builder.synthetic(_NS + '.Вставить("', target)
        out.copy(target)
        out.builder.synthetic('",', target)

    return [_Edit(prefix, emit), _insert(statement.span.end, ")", target)]


def _loop_controls(
    body: object,
) -> Iterator[ast.ContinueStatement | ast.BreakStatement]:
    from onec_runtime.bsl.language import generated_semantic_parser as ast

    stack = [body]
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.ForStatement, ast.WhileStatement)):
            continue
        if isinstance(node, (ast.ContinueStatement, ast.BreakStatement)):
            yield node
        stack.extend(reversed(tuple(children(node))))


def _loop_edits(parsed: ParsedCell, outer: ast.ForStatement) -> list[_Edit]:
    header = cast("ast.ForRangeHeader | ast.ForEachHeader", outer.Header)
    # Native loop syntax requires a bare variable. Publish its live value before
    # each body entry and copy user writes back at the transitions.
    temporary = f"__Jupyter1C_Счетчик{outer.span.start}"
    name = cast(str, header.Variable)
    varspan = parsed.identifier_span(header.span, name)
    body = cast("ast.CodeBlock", outer.Body)
    keyword = parsed.token_before(body.span.start, "ЦИКЛ", start=header.span.end)
    end = parsed.token_before(outer.span.end, "КОНЕЦЦИКЛА", start=body.span.start)
    publish = f'\n{_NS}.Вставить("{name}",{temporary});\n'
    sync = f"\n{temporary}={_NS}.{name};\n"
    edits = [
        _replace_synthetic(varspan, temporary),
        _insert(keyword.end, publish, varspan),
        _insert(end.start, ";" + sync, varspan),
    ]
    for node in _loop_controls(body):
        edits.append(_insert(node.span.start, sync, varspan))
    # Publish the temporary on the reached exit path, including zero iterations.
    edits.append(_insert(outer.span.end, ";" + publish, varspan))
    return edits


def _body_edits(
    parsed: ParsedCell, part: SyntaxPart, analysis: CellAnalysis
) -> list[_Edit]:
    from onec_runtime.bsl.language import generated_semantic_parser as ast

    edits: list[_Edit] = []
    for use in analysis.accesses[part.ordinal]:
        access = use.access
        assignment = access.direct_assignment
        if assignment is not None:
            edits.extend(_assignment_edits(parsed, assignment))
        elif use.is_message_call:
            edits.append(_replace_synthetic(access.root_span, _MESSAGE))
        elif use.root_kind is AccessRootKind.FRAME:
            edits.append(_replace_synthetic(access.root_span, _FRAME))
        elif use.root_kind is AccessRootKind.NOTEBOOK:
            edits.append(_insert(access.root_span.start, _NS + ".", access.root_span))
        elif use.call_head is not None:
            edits.append(_slot(use.call_head.span, use.call_head.path))
        elif use.root_kind is AccessRootKind.FREE:
            edits.append(_slot(access.root_span, access.root_name))

    # At a shared offset, close assignments and inner loops before outer sync.
    loops = [
        node for node in walk_nodes(part.node) if isinstance(node, ast.ForStatement)
    ]
    for loop in reversed(loops):
        edits.extend(_loop_edits(parsed, loop))
    return edits


def emit_body(parsed: ParsedCell, analysis: CellAnalysis) -> BodyTemplate | None:
    parts = tuple(p for p in parsed.items if p.declaration is None)
    if not parts:
        return None
    out = _Renderer(parsed.source.text)
    previous = None
    for part in parts:
        if previous is not None:
            if previous.ordinal + 1 == part.ordinal:
                if previous.extent.end < part.extent.start:
                    out.copy(SourceSpan(previous.extent.end, part.extent.start))
            else:
                out.builder.synthetic("\n", Boundary(part.extent.start, "right"))
        out.render(part.extent, _body_edits(parsed, part, analysis))
        previous = part
    return BodyTemplate(
        template=out.builder.finish(),
        placeholders=tuple(out.placeholders),
        requires_debug_context=analysis.requires_debug_context,
        potential_direct_write_roots=analysis.potential_direct_write_roots,
    )


def _inline_root(access: Access) -> _Edit:
    name = access.root_name
    span = access.root_span

    def emit(out: _Renderer) -> None:
        out.builder.synthetic(f'?({_NS}.Свойство("{name}"), {_NS}.', span)
        out.copy(span)
        out.builder.synthetic(f', {_GLOBAL}("{name}"))', span)

    return _Edit(span, emit)


def _helper_root(access: Access, helper: str) -> _Edit:
    return _replace_synthetic(access.root_span, f'{helper}("{access.root_name}")')


def emit_method(
    parsed: ParsedCell, part: SyntaxPart, analysis: CellAnalysis
) -> MethodDecl:
    decl = part.declaration
    if decl is None:
        raise ValueError("method emission requires a method declaration")
    edits: list[_Edit] = []
    if not decl.Export:
        body_start = cast("ast.MethodBody", decl.Body).span.start
        header_end = parsed.token_before(body_start, ")", start=decl.span.start).end
        separator = " " if body_start == header_end else ""
        edits.append(
            _insert(header_end, " Экспорт" + separator, Boundary(header_end, "left"))
        )

    for use in analysis.accesses[part.ordinal]:
        access = use.access
        if use.is_message_call:
            edits.append(_replace_synthetic(access.root_span, _MESSAGE))
            continue
        if use.root_kind is not AccessRootKind.FREE:
            continue
        if use.call_head is not None and use.call_head.qualified:
            edits.append(_helper_root(access, _RECEIVER))
        elif use.outer_postfix or (
            access.postfix
            and (access.has_index or use.role is not AccessRole.VALUE)
        ):
            edits.append(_helper_root(access, _ROOT))
        else:
            edits.append(_inline_root(access))

    out = _Renderer(parsed.source.text, normalize=True)
    out.render(part.extent, edits)
    return MethodDecl(
        name=cast(str, decl.Name), source=parsed.source, executable=out.builder.finish()
    )
