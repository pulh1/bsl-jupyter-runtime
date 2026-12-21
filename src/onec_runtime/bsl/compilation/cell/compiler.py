"""Static BSL compiler independent of session, Worker and execution routes."""

from __future__ import annotations

from onec_runtime.bsl.compilation.cell.compiled_cell import (
    BodyTemplate,
    CallPlaceholder,
    CompilationDiagnostic,
    CompiledCell,
    FreeRootPlaceholder,
    MethodDecl,
    Placeholder,
)
from onec_runtime.bsl.compilation.cell.emission import emit_body, emit_method
from onec_runtime.bsl.compilation.cell.semantics import analyze_cell
from onec_runtime.bsl.compilation.cell.syntax import parse_cell
from onec_runtime.bsl.language.lexer import BslLexError
from onec_runtime.bsl.language.parser_target import BslParseError, PythonParserTarget
from onec_runtime.bsl.source.artifacts import OriginalSource, SourceRef

__all__ = [
    "BodyTemplate",
    "BslCompiler",
    "CallPlaceholder",
    "CompilationDiagnostic",
    "CompiledCell",
    "FreeRootPlaceholder",
    "MethodDecl",
    "OriginalSource",
    "Placeholder",
    "SourceRef",
]

_PARSE_MESSAGES = {
    "unexpected_token": "Unexpected BSL token or end of input",
    "parser_recursion_limit": "BSL nesting exceeds the parser's available stack",
    "unterminated_string": "Unterminated string literal",
    "unterminated_date_literal": "Unterminated date literal",
    "unexpected_character": "Unexpected BSL character",
}


class BslCompiler:
    """Compile one exact author revision without retaining compiled cells."""

    def __init__(self) -> None:
        self._parser = PythonParserTarget.from_generated()

    def compile(
        self, source: str, source_ref: SourceRef
    ) -> CompiledCell | CompilationDiagnostic:
        """Compile one verified revision using a fresh parser cursor.

        Lexical and syntax errors stop analysis. Only a successful analysis
        produces methods and a body template, all sharing the original cell.
        """
        original = OriginalSource(ref=source_ref, text=source)
        parser = self._parser.new_instance()
        try:
            parsed = parse_cell(original, parser)
        except (BslLexError, BslParseError) as error:
            return CompilationDiagnostic(
                code=error.code,
                message=_PARSE_MESSAGES.get(error.code, "Invalid BSL source"),
                source_ref=source_ref,
                span=error.span,
            )
        analysis = analyze_cell(parsed)
        if isinstance(analysis, CompilationDiagnostic):
            return analysis
        declarations = tuple(
            emit_method(parsed, part, analysis)
            for part in parsed.items
            if part.declaration is not None
        )
        body = emit_body(parsed, analysis)
        return CompiledCell(visible=original, declarations=declarations, body=body)
