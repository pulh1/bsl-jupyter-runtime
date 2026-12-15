"""BSL compiler, parser, and execution-support exports."""

from importlib import import_module

_EXPORTS = {
    'MethodSyntaxInfo': 'onec_runtime.bsl.language.module_syntax',
    'ModuleIdentity': 'onec_runtime.bsl.language.module_syntax',
    'ModuleSyntaxIndex': 'onec_runtime.bsl.language.module_syntax',
    'ModuleSyntaxRegistry': 'onec_runtime.bsl.language.module_syntax',
    'BareName': 'onec_runtime.bsl.worker_projection_model',
    'BareNameKind': 'onec_runtime.bsl.worker_projection_model',
    'ParsedMethodModel': 'onec_runtime.bsl.worker_projection_model',
    'ParsedModuleModel': 'onec_runtime.bsl.worker_projection_model',
    'CommonModuleCatalogSnapshot': 'onec_runtime.bsl.module_catalog',
    'CommonModuleDescriptor': 'onec_runtime.bsl.module_catalog',
    'CommonModuleScope': 'onec_runtime.bsl.module_catalog',
    'SessionCommonModuleCatalog': 'onec_runtime.bsl.module_catalog',
    'LineIndex': 'onec_runtime.bsl.source.coordinates',
    'SourceSpan': 'onec_runtime.bsl.source.coordinates',
    'SourceUnitKind': 'onec_runtime.bsl.source.artifacts',
    'source_sha256': 'onec_runtime.bsl.source.artifacts',
    'MODULE_SCOPE_DEPENDENCY': 'onec_runtime.bsl.worker_dependency_resolver',
    'ResolvedMethodPlan': 'onec_runtime.bsl.worker_dependency_resolver',
    'ResolvedModulePlan': 'onec_runtime.bsl.worker_dependency_resolver',
    'resolve_worker_dependencies': 'onec_runtime.bsl.worker_dependency_resolver',
    'worker_model_candidate_names': 'onec_runtime.bsl.worker_dependency_resolver',
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> object:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module), name)
    globals()[name] = value
    return value
