"""Private syntax of one static notebook compilation."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterator
from dataclasses import dataclass, field, fields, is_dataclass
from typing import TYPE_CHECKING, cast

from onec_runtime.bsl.language.lexer import Token, tokenize
from onec_runtime.bsl.language.parser_target import PythonParserTarget
from onec_runtime.bsl.source.artifacts import OriginalSource
from onec_runtime.bsl.source.coordinates import SourceSpan

if TYPE_CHECKING:
    from onec_runtime.bsl.language import generated_semantic_parser as ast

    Expression = (
        ast.BinaryExpression
        | ast.UnaryExpression
        | ast.ConstantLiteral
        | ast.AccessChain
        | ast.ParenthesizedExpression
        | ast.NewExpression
        | ast.TernaryExpression
    )
    MethodDeclaration = ast.ProcedureDeclaration | ast.FunctionDeclaration


def children(node: object) -> Iterator[object]:
    """Yield immediate AST children in field and tuple order, skipping span metadata."""
    if not is_dataclass(node):
        return
    for attr in fields(node):
        if attr.name == "span":
            continue
        value = getattr(node, attr.name)
        if isinstance(value, tuple):
            yield from (item for item in value if is_dataclass(item))
        elif is_dataclass(value):
            yield value


def walk_nodes(root: object) -> Iterator[object]:
    """Visit parents before children without recursing down long access chains."""
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        # pop() takes the last child pushed, so push the first child last.
        stack.extend(reversed(tuple(children(node))))


@dataclass(frozen=True, slots=True)
class SyntaxPart:
    """One top-level method or statement in a mixed cell.

    `ordinal` indexes both ParsedCell.items and CellAnalysis.accesses.
    `node` is the parsed construct. `extent` is the original range to emit,
    including a statement's following semicolon when present.
    """

    ordinal: int
    node: object = field(repr=False)
    extent: SourceSpan

    @property
    def declaration(self) -> MethodDeclaration | None:
        from onec_runtime.bsl.language import generated_semantic_parser as ast

        if isinstance(self.node, ast.Method):
            return cast("MethodDeclaration", self.node.Declaration)
        return None


@dataclass(frozen=True, slots=True)
class ParsedCell:
    """Syntax and token positions for one unchanged `source` revision.

    `items` keeps methods and statements interleaved in source order.
    `token_starts` indexes `tokens` by original offset so edits can locate
    punctuation omitted from the AST without scanning the entire cell.
    """

    source: OriginalSource
    tokens: tuple[Token, ...] = field(repr=False)
    token_starts: tuple[int, ...] = field(repr=False)
    items: tuple[SyntaxPart, ...] = field(repr=False)

    def tokens_in(self, span: SourceSpan) -> Iterator[Token]:
        """Visit only tokens in this construct, without copying its subtree."""
        start = bisect_left(self.token_starts, span.start)
        end = bisect_left(self.token_starts, span.end)
        for index in range(start, end):
            token = self.tokens[index]
            if token.end > span.end:
                raise RuntimeError("generated span splits an author token")
            yield token

    def token_in(self, span: SourceSpan, expected: str) -> Token:
        for token in self.tokens_in(span):
            if token.type == expected:
                return token
        raise RuntimeError("generated construct lacks author token")

    def token_before(self, offset: int, expected: str, *, start: int) -> Token:
        """Require the preceding token, allowing trivia up to the boundary."""
        index = bisect_left(self.token_starts, offset)
        if index:
            token = self.tokens[index - 1]
            if start <= token.start and token.end <= offset and token.type == expected:
                return token
        raise RuntimeError("generated boundary lacks preceding author token")

    def identifier_span(self, span: SourceSpan, name: str) -> SourceSpan:
        """Require the first identifier in the construct to match the declared name."""
        token = self.token_in(span, "ID")
        if token.text != name:
            raise RuntimeError("generated identifier disagrees with author token")
        return token.span


def parse_cell(source: OriginalSource, parser: PythonParserTarget) -> ParsedCell:
    """Parse once, keeping all part extents relative to the complete cell."""
    from onec_runtime.bsl.language import generated_semantic_parser as ast

    tokens = tuple(tokenize(source.text))
    token_starts = tuple(t.start for t in tokens)
    root = parser.parse_tokens_ast(tokens, "ЯчейкаНоутбука")
    items: list[SyntaxPart] = []
    for ordinal, node in enumerate(root.Elements.Items):
        start, end = node.span.start, node.span.end
        if not isinstance(node, ast.Method):
            i = bisect_left(token_starts, end)
            if i < len(tokens) and tokens[i].type == ";":
                end = tokens[i].end
        items.append(
            SyntaxPart(ordinal=ordinal, node=node, extent=SourceSpan(start, end))
        )
    return ParsedCell(
        source=source, tokens=tokens, token_starts=token_starts, items=tuple(items)
    )
