from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Self

from onec_runtime.bsl.language.lexer import Token, tokenize
from onec_runtime.bsl.language.parser_artifact_identity import (
    ParserArtifactManifest,
    verify_parser_artifact_manifest,
)
from onec_runtime.bsl.source.coordinates import LineIndex, SourceSpan

if TYPE_CHECKING:
    from onec_runtime.bsl.language.generated_semantic_parser import (
        GeneratedParseError,
        GeneratedParser,
    )


def _cursor_span(tokens: Sequence[Token], position: int) -> SourceSpan:
    """Point at the next token, or just after the last token at EOF."""
    if position < len(tokens):
        offset = tokens[position].start
    else:
        offset = tokens[-1].end if tokens else 0
    return SourceSpan(offset, offset)


class BslParseError(ValueError):
    def __init__(
        self,
        message: str,
        *,
        span: SourceSpan = SourceSpan(0, 0),
        code: str = "parse_error",
    ) -> None:
        super().__init__(message)
        self.span = span
        self.code = code

    @classmethod
    def recursion_limit(cls, tokens: Sequence[Token], position: int) -> Self:
        return cls(
            "BSL nesting exceeds the parser's available stack",
            span=_cursor_span(tokens, position),
            code="parser_recursion_limit",
        )


class PythonParserTarget:
    """Run one cursor of a generated semantic parser artifact."""

    def __init__(
        self,
        generated_parser_type: type[GeneratedParser],
        generated_error: type[GeneratedParseError],
        manifest: ParserArtifactManifest,
    ) -> None:
        self._entrypoint_keys = {
            production: key for key, production in manifest.entrypoints
        }
        self._generated_parser_type = generated_parser_type
        self.generated_parser = generated_parser_type()
        self.generated_error = generated_error
        self.manifest = manifest

    @classmethod
    def from_generated(cls) -> PythonParserTarget:
        """Load packaged code and allocate one mutable parser cursor."""
        from onec_runtime.bsl.language import generated_semantic_parser

        return cls(
            generated_semantic_parser.GeneratedParser,
            generated_semantic_parser.GeneratedParseError,
            verify_parser_artifact_manifest(
                generated_semantic_parser.PARSER_ARTIFACT_MANIFEST_JSON
            ),
        )

    def new_instance(self) -> PythonParserTarget:
        """Reuse generated code while keeping parser cursor state controller-local."""
        return PythonParserTarget(
            self._generated_parser_type,
            self.generated_error,
            self.manifest,
        )

    def parse_tokens_ast(
        self,
        tokens: Sequence[Token],
        entrypoint: str,
    ) -> Any:
        entrypoint_name = self._entrypoint_keys.get(entrypoint)
        if entrypoint_name is None:
            raise ValueError(f"Unknown parser entrypoint production {entrypoint!r}")
        try:
            return self.generated_parser.parse(tokens, entrypoint_name)
        except RecursionError as error:
            # The direct parser advances this cursor as each token is consumed.
            position = getattr(self.generated_parser, "_position", None)
            if position is None:
                raise
            raise BslParseError.recursion_limit(tokens, position) from error
        except self.generated_error as error:
            point = _cursor_span(tokens, error.position)
            raise BslParseError(
                f"Unexpected {error.actual!r} at {point.start}; expected {error.expected!r}",
                span=point,
                code="unexpected_token",
            ) from error


def parse_raw_module(
    source: str,
    parser_target: PythonParserTarget,
) -> tuple[Any, tuple[Token, ...]]:
    """Parse a raw BSL module while retaining directive-covered source code.

    Each leading preprocessor line is validated by the grammar's directive
    entrypoint. Only those line tokens are omitted from the module token view;
    all returned tokens and AST spans keep their offsets in ``source``.
    """
    tokens = tuple(tokenize(source))
    module_tokens: list[Token] = []
    lines = LineIndex(source)
    position = 0
    while position < len(tokens):
        token = tokens[position]
        if token.type != "#":
            module_tokens.append(token)
            position += 1
            continue

        line = lines.line_range(lines.offset_to_line_column(token.start)[0])
        line_start = line.start
        indentation = source[line_start : token.start]
        if not all(character.isspace() for character in indentation):
            module_tokens.append(token)
            position += 1
            continue

        line_end = line.end
        directive_start = position
        while position < len(tokens) and tokens[position].start < line_end:
            position += 1
        parser_target.parse_tokens_ast(
            tokens[directive_start:position],
            "ДирективаПрепроцессора",
        )

    root = parser_target.parse_tokens_ast(tuple(module_tokens), "Модуль")
    return root, tokens
