"""Resolve server module names once, independently of generation selection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from onec_runtime.bsl.compilation.module.compiled_module import ModuleDiagnostic, ModuleInfo
from onec_runtime.bsl.source.coordinates import SourceSpan

if TYPE_CHECKING:
    from onec_runtime.bsl.compilation.module.syntax import MethodSyntax, ModuleSyntax, Scope
    from onec_runtime.bsl.source.artifacts import SourceRef


WORKER_PLATFORM_GLOBALS = frozenset({
    "статуссообщения",
    "режимзаписидокумента",
    "символы",
    "кодировкатекста",
    "справочники",
    "документы",
    "журналыдокументов",
    "регистрысведений",
    "регистрынакопления",
    "регистрыбухгалтерии",
    "регистрырасчета",
    "планывидовхарактеристик",
    "планысчетов",
    "планывидоврасчета",
    "планыобмена",
    "бизнеспроцессы",
    "задачи",
    "критерииотбора",
    "последовательности",
    "константы",
    "перечисления",
    "внешниеобработки",
    "внешниеотчеты",
    "обработки",
    "отчеты",
    "метаданные",
    "параметрысеанса",
    "частидаты",
    "обходрезультатазапроса",
    "видсравнениякомпоновкиданных",
    "типгруппыэлементовотборакомпоновкиданных",
    "цветастиля",
})


@dataclass(frozen=True, slots=True, repr=False)
class Binding:
    """The spelling to declare and the author occurrence that requires it."""

    name: str
    span: SourceSpan


@dataclass(frozen=True, slots=True, repr=False)
class ScopeBindings:
    implicit: tuple[Binding, ...]
    dependencies: tuple[Binding, ...]


@dataclass(frozen=True, slots=True, repr=False)
class ResolvedMethod:
    syntax: MethodSyntax
    bindings: ScopeBindings


@dataclass(frozen=True, slots=True, repr=False)
class ResolvedModule:
    implicit: tuple[Binding, ...]
    methods: tuple[ResolvedMethod, ...]
    dependencies: tuple[Binding, ...]


def _ordered(bindings: dict[str, Binding]) -> tuple[Binding, ...]:
    return tuple(bindings[key] for key in sorted(bindings))


def _resolve_scope(
    ref: SourceRef, scope: Scope, enclosing: frozenset[str], modules: dict[str, str],
) -> ScopeBindings | ModuleDiagnostic:
    if scope.execute is not None:
        return ModuleDiagnostic("dynamic_execute", ref, scope.execute)
    implicit: dict[str, Binding] = {}
    dependencies: dict[str, Binding] = {}
    for use in scope.free_roots(enclosing):
        key = use.name.casefold()
        module = modules.get(key)
        if use.role == "write":
            if module is not None:
                return ModuleDiagnostic("forbidden_global_write", ref, use.span)
            implicit.setdefault(key, Binding(use.name, use.span))
        elif module is not None:
            dependencies.setdefault(key, Binding(module, use.span))
    return ScopeBindings(_ordered(implicit), _ordered(dependencies))


def resolve_names(
    syntax: ModuleSyntax, available: tuple[ModuleInfo, ...],
) -> ResolvedModule | ModuleDiagnostic:
    """Resolve all module bindings before methods, even for trailing assignments."""
    ref = syntax.source.ref
    modules = {m.name.casefold(): m.name for m in available}
    module = _resolve_scope(ref, syntax.scope, WORKER_PLATFORM_GLOBALS, modules)
    if isinstance(module, ModuleDiagnostic):
        return module
    if module.dependencies:
        first = min(use.span for use in module.dependencies)
        return ModuleDiagnostic("module_scope_dependency", ref, first)

    enclosing = WORKER_PLATFORM_GLOBALS | syntax.scope.declared_names | frozenset(
        local.name.casefold() for local in module.implicit
    )
    method_names: set[str] = set()
    methods: list[ResolvedMethod] = []
    dependencies: dict[str, Binding] = {}
    for method in syntax.methods:
        # Method names are unique in their own namespace. They never bind values.
        key = method.info.name.casefold()
        if key in method_names:
            return ModuleDiagnostic("ambiguous_module_dependency", ref, method.name_span)
        method_names.add(key)
        bindings = _resolve_scope(ref, method.scope, enclosing, modules)
        if isinstance(bindings, ModuleDiagnostic):
            return bindings
        methods.append(ResolvedMethod(method, bindings))
        for dependency in bindings.dependencies:
            dependencies.setdefault(dependency.name.casefold(), dependency)
    return ResolvedModule(module.implicit, tuple(methods), _ordered(dependencies))
