"""Build and compare BSL parsers in development tools and tests."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
import sys
from typing import Any

from onec_runtime.bsl.language.lexer import Token
from onec_runtime.bsl.language.parser_target import (
    BslParseError,
    PythonParserTarget,
)
from onec_runtime.bsl.source.coordinates import SourceSpan
from onec_runtime_build.parser_artifact_identity import (
    ParserArtifactManifest,
    build_parser_artifact_manifest,
    parsergen_package_sha256,
)


BSL_ENTRYPOINTS = {
    "module": "Модуль",
    "notebook": "БлокНоутбука",
    "notebook_cell": "ЯчейкаНоутбука",
    "expression": "ОтдельноеВыражение",
    "statement": "ОтдельнаяИнструкция",
    "preprocessor": "ДирективаПрепроцессора",
}


@dataclass(frozen=True, slots=True)
class ParseNode:
    production: str
    alternative: int
    children: tuple["ParseNode | Token", ...]


@dataclass(slots=True)
class DevelopmentParserTarget:
    """A validated grammar build and its interpreted comparison cursor."""

    grammar_path: Path
    generated: Any
    generated_source: str
    manifest: ParserArtifactManifest
    parser_ir: Any
    validation_warnings: tuple[dict[str, str], ...]
    _resolved: Any = field(repr=False)
    _analysis: Any = field(repr=False)
    _tokens: Sequence[Token] = field(default=(), init=False, repr=False)
    _position: int = field(default=0, init=False, repr=False)

    def generated_target(self) -> PythonParserTarget:
        """Load the generated source into a fresh parser target."""
        namespace: dict[str, Any] = {}
        exec(compile(self.generated_source, str(self.grammar_path), "exec"), namespace)
        return PythonParserTarget(
            namespace["GeneratedParser"],
            namespace["GeneratedParseError"],
            entrypoints=self.manifest.entrypoints,
        )

    def parse_tokens_interpreted(
        self,
        tokens: Sequence[Token],
        entrypoint: str,
    ) -> ParseNode:
        self._tokens = tokens
        self._position = 0
        node = self._production(entrypoint)
        if self._position != len(self._tokens):
            token = self._tokens[self._position]
            raise BslParseError(
                f"Unexpected {token.text!r} at {token.start}",
                span=SourceSpan(token.start, token.start),
                code="unexpected_token",
            )
        return node

    def recognize_tokens_interpreted(
        self,
        tokens: Sequence[Token],
        entrypoint: str,
    ) -> None:
        self._tokens = tokens
        self._position = 0
        self._recognize_production(entrypoint)
        if self._position != len(self._tokens):
            token = self._tokens[self._position]
            raise BslParseError(
                f"Unexpected {token.text!r} at {token.start}",
                span=SourceSpan(token.start, token.start),
                code="unexpected_token",
            )

    def _lookahead_matches(self, word: tuple[str, ...]) -> bool:
        end = self._position + len(word)
        actual = tuple(token.type for token in self._tokens[self._position:end])
        if len(actual) < len(word):
            actual += ("$",) * (len(word) - len(actual))
        return actual == word

    def _production(self, name: str) -> ParseNode:
        alternatives = self._resolved.productions[name]
        matches = [
            (alternative_number, alternative)
            for alternative_number, alternative in enumerate(alternatives, start=1)
            if any(
                self._lookahead_matches(word)
                for word in self._analysis.select[(name, alternative_number)]
            )
        ]
        if len(matches) != 1:
            lookahead = [
                token.type
                for token in self._tokens[
                    self._position : self._position + self._analysis.k
                ]
            ]
            offset = self._current_offset()
            raise BslParseError(
                f"No unique alternative for {name} at {lookahead}",
                span=SourceSpan(offset, offset),
                code="ambiguous_alternative",
            )
        alternative_number, alternative = matches[0]
        children: list[ParseNode | Token] = []
        for symbol in alternative.symbols:
            if hasattr(symbol, "token_types"):
                if self._position >= len(self._tokens):
                    offset = self._current_offset()
                    raise BslParseError(
                        f"Unexpected end while parsing {name}",
                        span=SourceSpan(offset, offset),
                        code="unexpected_end",
                    )
                token = self._tokens[self._position]
                if token.type not in symbol.token_types:
                    raise BslParseError(
                        f"Expected {sorted(symbol.token_types)}, got {token.type} at {token.start}",
                        span=SourceSpan(token.start, token.start),
                        code="unexpected_token",
                    )
                self._position += 1
                children.append(token)
            else:
                children.append(self._production(symbol.name))
        return ParseNode(name, alternative_number, tuple(children))

    def _recognize_production(self, name: str) -> None:
        alternatives = self._resolved.productions[name]
        matches = [
            alternative
            for alternative_number, alternative in enumerate(alternatives, start=1)
            if any(
                self._lookahead_matches(word)
                for word in self._analysis.select[(name, alternative_number)]
            )
        ]
        if len(matches) != 1:
            lookahead = [
                token.type
                for token in self._tokens[
                    self._position : self._position + self._analysis.k
                ]
            ]
            offset = self._current_offset()
            raise BslParseError(
                f"No unique alternative for {name} at {lookahead}",
                span=SourceSpan(offset, offset),
                code="ambiguous_alternative",
            )
        for symbol in matches[0].symbols:
            if hasattr(symbol, "token_types"):
                if self._position >= len(self._tokens):
                    offset = self._current_offset()
                    raise BslParseError(
                        f"Unexpected end while parsing {name}",
                        span=SourceSpan(offset, offset),
                        code="unexpected_end",
                    )
                token = self._tokens[self._position]
                if token.type not in symbol.token_types:
                    raise BslParseError(
                        f"Expected {sorted(symbol.token_types)}, got "
                        f"{token.type} at {token.start}",
                        span=SourceSpan(token.start, token.start),
                        code="unexpected_token",
                    )
                self._position += 1
            else:
                self._recognize_production(symbol.name)

    def _current_offset(self) -> int:
        if self._position < len(self._tokens):
            return self._tokens[self._position].start
        return self._tokens[-1].end if self._tokens else 0


def replace_generated_section(text: str, name: str, replacement: str) -> str:
    """Replace precisely one parsergen-owned marker section."""
    open_marker = f"# <parsergen:{name}>"
    close_marker = f"# </parsergen:{name}>"
    if text.count(open_marker) != 1 or text.count(close_marker) != 1:
        raise RuntimeError(
            f"generated {name} section must contain exactly one open and close marker"
        )
    open_index = text.index(open_marker)
    close_index = text.index(close_marker)
    if open_index >= close_index:
        raise RuntimeError(f"generated {name} section markers are out of order")
    replacement = replacement.rstrip("\n")
    content = "" if not replacement else f"\n{replacement}"
    return (
        text[: open_index + len(open_marker)]
        + content
        + "\n"
        + text[close_index:]
    )


def _raise_if_errors(diagnostics: Iterable[Any], stage: str) -> None:
    errors = tuple(
        item
        for item in diagnostics
        if getattr(getattr(item, "severity", None), "value", None) == "error"
    )
    if errors:
        raise RuntimeError(f"combined grammar {stage} failed: {errors}")


def build_combined_development_target(
    grammar_path: Path,
    parsergen_src: Path,
    *,
    entrypoints: Mapping[str, str] = BSL_ENTRYPOINTS,
    lookahead: int = 2,
    artifact_role: str = "bsl-development-combined",
    runtime_source_span: bool = False,
) -> DevelopmentParserTarget:
    """Validate and generate a combined grammar for either development or packaging."""
    parsergen_src = parsergen_src.resolve()
    parsergen_location = str(parsergen_src)
    if parsergen_location not in sys.path:
        sys.path.insert(0, parsergen_location)

    import parsergen

    expected_package = (parsergen_src / "parsergen").resolve()
    if not parsergen.__file__ or Path(parsergen.__file__).resolve().parent != expected_package:
        raise RuntimeError("parsergen import did not use the requested source")

    from parsergen.analysis import compute_analysis
    from parsergen.grammar_parser import parse_grammar
    from parsergen.parser_ir import build_parser_ir
    from parsergen.python_direct_codegen import PYTHON_SEMANTIC_BACKEND_ID
    from parsergen.python_semantic_codegen import generate_python_semantic_parser
    from parsergen.resolver import resolve_grammar
    from parsergen.validation import validate_grammar

    grammar_bytes = grammar_path.read_bytes()
    parsed = parse_grammar(grammar_bytes.decode("utf-8"), str(grammar_path))
    _raise_if_errors(parsed.diagnostics, "parse")
    if parsed.grammar is None or parsed.source_grammar is None or parsed.lowering is None:
        raise RuntimeError(f"combined grammar parse failed: {parsed.diagnostics}")

    resolution = resolve_grammar(parsed.grammar)
    _raise_if_errors(resolution.diagnostics, "resolution")
    if resolution.grammar is None:
        raise RuntimeError(f"combined grammar resolution failed: {resolution.diagnostics}")

    # The validator reports missing entrypoints. Analysis requires known roots.
    starts = tuple(
        production
        for production in entrypoints.values()
        if production in resolution.grammar.productions
    )
    analysis = compute_analysis(resolution.grammar, lookahead, starts)
    validation = validate_grammar(
        parsed.grammar,
        resolution.grammar,
        analysis,
        entrypoints,
        (*parsed.diagnostics, *resolution.diagnostics),
        lowering=parsed.lowering,
        source_grammar=parsed.source_grammar,
    )
    _raise_if_errors(validation.diagnostics, "validation")

    parser_ir = build_parser_ir(
        parsed.source_grammar,
        parsed.lowering,
        resolution.grammar,
        analysis,
        entrypoint_productions=starts,
    )
    generated = generate_python_semantic_parser(
        parsed.source_grammar,
        parser_ir,
        entrypoints,
    )
    production_names = tuple(
        production.name for production in parsed.source_grammar.productions
    )
    package_sha256 = parsergen_package_sha256(parsergen_src)
    manifest = build_parser_artifact_manifest(
        backend_id=PYTHON_SEMANTIC_BACKEND_ID,
        artifact_role=artifact_role,
        grammar_bytes=grammar_bytes,
        parsergen_package_sha256=package_sha256,
        entrypoints=tuple(entrypoints.items()),
        lookahead=lookahead,
        production_names=production_names,
        optimizer_options=(("parser_ir_optimized", True),),
        codegen_options=(("runtime_source_span", runtime_source_span),),
    )
    generated_source = generated.module_text
    if runtime_source_span:
        generated_source = replace_generated_section(
            generated_source,
            "source-span",
            "from onec_runtime.bsl.source.coordinates import SourceSpan",
        )
    return DevelopmentParserTarget(
        grammar_path=grammar_path,
        generated=generated,
        generated_source=generated_source,
        manifest=manifest,
        parser_ir=parser_ir,
        validation_warnings=tuple(
            {"code": item.code, "message": item.message}
            for item in validation.diagnostics
            if item.severity.value != "error"
        ),
        _resolved=resolution.grammar,
        _analysis=analysis,
    )
