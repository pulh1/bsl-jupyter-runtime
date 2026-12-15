"""BSL statement rules that depend on the shape of the parsed operands."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from onec_runtime.bsl.source.coordinates import SourceSpan

if TYPE_CHECKING:
    from onec_runtime.bsl.language import generated_semantic_parser as ast


def invalid_raise_continuation(params: ast.RaiseCallParameters) -> SourceSpan | None:
    """Multiple argument slots preclude continuing a parenthesized expression."""
    call = cast("ast.CallArguments", params.Arguments)
    # Omitted arguments still occupy a slot. Preserve the existing empty form.
    if len(cast(tuple[object, ...], call.Items)) < 2:
        return None
    postfix = cast("tuple[ast.MemberAccess | ast.IndexAccess, ...]", params.Postfix)
    if postfix:
        return postfix[0].span
    tail = cast("ast.ExpressionTail", params.Tail)
    return tail.span if tail.span.length else None
