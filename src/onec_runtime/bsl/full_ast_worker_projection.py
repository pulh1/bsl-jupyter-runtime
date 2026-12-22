"""Project server syntax into the catalog-independent Worker model."""

from __future__ import annotations

from onec_runtime.bsl.compilation.module.preprocessor import select_server_effective_tokens
from onec_runtime.bsl.compilation.module.syntax import Scope, project_scopes
from onec_runtime.bsl.language import generated_semantic_parser as generated
from onec_runtime.bsl.language.lexer import Token, tokenize
from onec_runtime.bsl.language.module_syntax import ModuleSyntaxIndex
from onec_runtime.bsl.language.parser_target import PythonParserTarget
from onec_runtime.bsl.source.artifacts import source_sha256
from onec_runtime.bsl.worker_projection_model import (
    BareName,
    BareNameKind,
    ParsedMethodModel,
    ParsedModuleModel,
)
from onec_runtime.performance_profile import PhaseRecorder


def _bare_names(scope: Scope) -> tuple[BareName, ...]:
    spellings: dict[str, str] = {}
    kinds: dict[str, BareNameKind] = {}
    for use in scope.occurrences:
        key = use.name.casefold()
        spellings.setdefault(key, use.name)
        kind = BareNameKind.BARE_WRITE if use.role == "write" else BareNameKind.READ
        kinds[key] = kinds[key] | kind if key in kinds else kind
    return tuple(BareName(name, key, kinds[key]) for key, name in spellings.items())


def project_full_ast_module(
    source: str,
    root: object,
    tokens: tuple[Token, ...],
) -> ParsedModuleModel:
    """Project Worker and shared syntax facts without retaining AST or tokens."""
    if not isinstance(root, generated.Module):
        raise TypeError("root must be a generated Module")
    if type(tokens) is not tuple:
        raise TypeError("tokens must be an immutable tuple")

    scope, methods = project_scopes(source, root, tokens)
    digest = source_sha256(source)
    return ParsedModuleModel(
        source_sha256=digest,
        module_variables=tuple(sorted(scope.declared_names)),
        module_bare_names=_bare_names(scope),
        methods=tuple(
            ParsedMethodModel(
                name=method.info.name,
                normalized_name=method.info.name.casefold(),
                exported=method.exported,
                declaration_span=method.info.span,
                alias_declaration_offset=method.declaration_offset,
                alias_initializer_offset=method.initializer_offset,
                declared_names=tuple(sorted(method.scope.declared_names)),
                bare_names=_bare_names(method.scope),
            ) for method in methods
        ),
        syntax_index=ModuleSyntaxIndex(digest, tuple(m.info for m in methods)),
    )


def parse_full_ast_module(
    source: str,
    *,
    profiler: PhaseRecorder | None = None,
) -> ParsedModuleModel:
    """Parse once and retain only the Worker model and shared syntax index."""
    tokens = tuple(tokenize(source))
    effective = select_server_effective_tokens(source, tokens)
    target = PythonParserTarget.from_generated()

    def parse_root() -> object:
        return target.parse_tokens_ast(effective, "Модуль")

    root = (
        parse_root()
        if profiler is None
        else profiler.measure_parser("full_module_parses", parse_root)
    )

    def extract() -> ParsedModuleModel:
        return project_full_ast_module(
            source,
            root,
            effective,
        )

    return extract() if profiler is None else profiler.measure("ast_model_extract", extract)


__all__ = [
    "parse_full_ast_module",
    "project_full_ast_module",
]
