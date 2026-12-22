"""Prepare an entire packet before resolving its first module dependency."""
from dataclasses import replace

from onec_runtime.bsl.compilation.module.compiled_module import ModuleDiagnostic, ModuleInfo
from onec_runtime.bsl.compilation.module.emission import compile_module
from onec_runtime.bsl.compilation.module.semantics import WORKER_PLATFORM_GLOBALS
from onec_runtime.bsl.compilation.module.syntax import candidate_names, is_identifier, parse_module
from onec_runtime.bsl.language.lexer import BslLexError
from onec_runtime.bsl.language.parser_target import BslParseError
from onec_runtime.bsl.source.artifacts import OriginalSource, SourceRef, SourceUnitKind, source_sha256
from onec_runtime.domain.worker.catalog import CatalogError, WorkerCatalog
from onec_runtime.domain.worker.composition import ModuleOrigin, SelectedModule, WorkerComposition
from onec_runtime.domain.worker.generation import WorkerSnapshot

from .inputs import ModuleInput, PreparationError, RevisionSource, TemporaryModule
from .metadata import MetadataPort


def _sources(inputs: tuple[ModuleInput, ...], revisions: RevisionSource):
    if not isinstance(inputs, tuple) or not inputs:
        raise PreparationError("empty_module_packet")
    result = {}
    for item in inputs:
        if isinstance(item, TemporaryModule):
            if not isinstance(item.text, str):
                raise PreparationError("invalid_module_text")
            name = item.name
            origin = ModuleOrigin.TEMPORARY
        elif isinstance(item, OriginalSource) and item.ref.kind in (
            SourceUnitKind.MODULE, SourceUnitKind.TEST_MODULE,
        ):
            name = item.ref.unit_id
            origin = ModuleOrigin.PROJECT
        else:
            raise PreparationError("invalid_module_source")
        if not isinstance(name, str) or not is_identifier(name):
            raise PreparationError("invalid_module_name")
        key = name.casefold()
        if (key in result or key in WORKER_PLATFORM_GLOBALS
                or key in {"worker", "runtimeworkeractivegeneration", "__onecworkerretainedroots"}
                or key.startswith(("__jupyter1c_", "__onecworkerprepared_"))):
            raise PreparationError("module_name_conflict")
        if isinstance(item, TemporaryModule):
            ref = SourceRef(SourceUnitKind.MODULE, name, revisions.next(name), source_sha256(item.text))
            item = OriginalSource(ref, item.text)
        result[key] = (origin, item)
    return result


def prepare_modules(
    snapshot: WorkerSnapshot, sources: tuple[ModuleInput, ...], metadata: MetadataPort | None,
    catalog: WorkerCatalog, revisions: RevisionSource,
) -> WorkerComposition:
    """Prepare the full composition for one mixed packet of module revisions.

    Resolve names against the whole proposed selection. Reuse compiled code
    for identical text while binding it to the submitted source revision.
    PreparationError rejects the packet before any target action.
    """
    packet = _sources(sources, revisions)
    selected = {item.name.casefold(): item for item in snapshot.modules}
    required = tuple(s.ref.unit_id for kind, s in packet.values() if kind == ModuleOrigin.PROJECT)
    if required and metadata is None:
        raise PreparationError("project_required")
    names = {key: item.name for key, item in selected.items()}
    candidates = {}
    parsed = {}
    for key, (_, source) in packet.items():
        names[key] = source.ref.unit_id
        prior = selected.get(key)
        if prior is not None and prior.compiled.source.text == source.text:
            continue
        try:
            syntax = parse_module(source)
        except (BslLexError, BslParseError) as error:
            raise PreparationError(
                "invalid_module", ModuleDiagnostic(error.code, source.ref, error.span)
            ) from None
        parsed[key] = syntax
        for candidate in candidate_names(syntax):
            candidates.setdefault(candidate.casefold(), candidate)

    available = {}
    if metadata is not None:
        temporary = tuple(
            item.name for key, item in selected.items()
            if key not in packet and item.origin == ModuleOrigin.TEMPORARY
        ) + tuple(s.ref.unit_id for kind, s in packet.values() if kind == ModuleOrigin.TEMPORARY)
        facts = metadata.resolve(tuple(candidates.values()), required, temporary)
        try:
            catalog.accept_metadata(facts)
        except CatalogError as error:
            raise PreparationError("configuration_changed") from error
        available.update((m.name.casefold(), m) for m in facts.modules)
    for key, name in names.items():
        available.setdefault(key, ModuleInfo(name, "server"))
    context = tuple(available[key] for key in sorted(available))
    replacements = []
    for key, (origin, source) in packet.items():
        if key in parsed:
            compiled = compile_module(parsed[key], context)
            if isinstance(compiled, ModuleDiagnostic):
                raise PreparationError("invalid_module", compiled)
        else:
            compiled = replace(selected[key].compiled, source=source)
        replacements.append(SelectedModule(compiled, origin))
    try:
        return catalog.plan_modules(snapshot, tuple(replacements))
    except ValueError as error:
        raise PreparationError("module_origin_conflict") from error
