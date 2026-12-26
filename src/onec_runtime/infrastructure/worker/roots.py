"""BSL for the target-owned candidate, active and retained root references."""
from uuid import UUID

from onec_runtime.application.worker.ports import PreparedRoot, TargetPlan
from onec_runtime.domain.worker.composition import ModuleOrigin
from onec_runtime.domain.worker.generation import WorkerGeneration

from .literals import bsl_string_literal as literal
from .receipts import Manifest, prefix

_CONTEXT = "e1cRuntimeКонтекст"
_ACTIVE = '"RuntimeWorkerActiveGeneration"'
_RETAINED = '"__OnecWorkerRetainedRoots"'


def _candidate_key(attempt_id: UUID) -> str:
    return literal(f"__OnecWorkerPrepared_{attempt_id.hex}")


def _identity(
    placement_id: UUID, root: Manifest | TargetPlan, attempt_id: UUID, previous_root: str,
) -> dict[str, str]:
    return {
        "TransactionId": literal(str(attempt_id)),
        "TargetId": literal(str(placement_id)),
        "Generation": str(root.generation),
        "ManifestSha256": literal(root.manifest_id),
        "RootKey": literal(root.root_key),
        "PreviousRootKey": literal(previous_root),
    }


def _guard(condition: str) -> str:
    return f'Если {condition} Тогда ВызватьИсключение "Worker guard"; КонецЕсли;'


def build_prepare(placement_id: UUID, manifest: Manifest, attempt_id: UUID, previous_root: str) -> str:
    head = prefix(placement_id, "prepare_root", manifest, attempt_id, previous_root)
    graph = manifest.composition
    # Вычислить resolves local names before configuration modules.
    reserved = {edge.name.casefold() for edge in graph.wiring if edge.kind == "original"}

    def local(name: str) -> str:
        while name.casefold() in reserved:
            name += "_"
        return name

    creating = local("СоздаетсяWorker")
    candidate = local("КандидатWorker")
    objects = local("ОбъектыWorker")
    instance = local("ОбъектWorker")
    source = local("ИсточникWorker")
    target = local("ПолучательWorker")
    exports = local("ЭкспортыWorker")
    items = local("СписокWorker")
    root = local("КореньWorker")
    error = local("ОшибкаWorker")
    marker = local("МеткаWorker")
    location = local("ПозицияWorker")
    lines = [
        f'{creating} = "";',
        f"{candidate} = Неопределено;",
        "Попытка",
        f"{objects} = Новый Соответствие;",
    ]
    for module in graph.modules:
        if module.origin == ModuleOrigin.TEMPORARY:
            lines.append(_guard(
                f"Метаданные.ОбщиеМодули.Найти({literal(module.name)}) <> Неопределено"
            ))

    # Constructors can run user code. Never repeat one to probe or to wire its receiver.
    for registration in manifest.registrations:
        lines.extend((
            f"{creating} = {literal(registration.registration_name)};",
            f"{instance} = ВнешниеОбработки.Создать({creating}, Ложь);",
            f'{creating} = "";',
            _guard(f"{instance} = Неопределено"),
            f"{objects}.Вставить({literal(registration.name)}, {instance});",
        ))
    for edge in graph.wiring:
        name = literal(edge.name)
        receiver = (
            f"{objects}.Получить({name})"
            if edge.kind == "overloaded" else f"Вычислить({name})"
        )
        lines.extend((
            f"{source} = {objects}.Получить({literal(edge.source)});",
            f"{target} = {receiver};",
            _guard(f"{target} = Неопределено"),
            f"{source}.{edge.field} = {target};",
            _guard(f"ТипЗнч({source}.{edge.field}) <> ТипЗнч({target})"),
        ))
    lines.append(f"{exports} = Новый Массив;")
    for module, method in graph.exports:
        path = method if module == "Worker" else f"{module}.{method}"
        lines.append(f"{exports}.Добавить({literal(path)});")

    lines.extend((
        f'{items} = Новый Структура("Kind,Items", "OnecWorkerExportsV1", '
        f'Новый ФиксированныйМассив({exports}));',
        f"{root} = Новый Структура;",
    ))
    for key, value in _identity(placement_id, manifest, attempt_id, previous_root).items():
        lines.append(f"{root}.Вставить({literal(key)}, {value});")
    lines.extend((
        f'{root}.Вставить("Modules", Новый ФиксированноеСоответствие({objects}));',
        f'{root}.Вставить("Exports", Новый ФиксированнаяСтруктура({items}));',
        f"{candidate} = Новый ФиксированнаяСтруктура({root});",
        "Исключение",
        f'Результат = {literal(head + "rejected")};',
        f'Если {creating} <> "" Тогда',
        f"{error} = ПодробноеПредставлениеОшибки(ИнформацияОбОшибке());",
        f'{marker} = "{{ВнешняяОбработка." + {creating} + ".МодульОбъекта(";',
        f'Если СтрЗаканчиваетсяНа(СокрЛП({error}), "[ОшибкаКомпиляцииВстроенногоЯзыка]") '
        f'И СтрНайти({error}, {marker}) > 0 Тогда',
        f'Результат = {literal(head + "compile|")} + {creating};',
        f'{location} = Сред({error}, СтрНайти({error}, {marker}) + СтрДлина({marker}), 24);',
        f'Если СтрНайти({location}, ")") > 0 Тогда',
        f'Результат = Результат + "|" + Лев({location}, СтрНайти({location}, ")") - 1);',
        "КонецЕсли;",
        "КонецЕсли;",
        "КонецЕсли;",
        "КонецПопытки;",
        f"Если {candidate} <> Неопределено Тогда",
        f"{_CONTEXT}.Вставить({_candidate_key(attempt_id)}, {candidate});",
        f'Результат = {literal(head + "confirmed")};',
        "КонецЕсли;",
    ))
    return "\n".join(lines)


def _prepared_guard(placement_id: UUID, plan: TargetPlan) -> list[str]:
    lines = [
        "КандидатWorker = Неопределено;",
        _guard(f"Не {_CONTEXT}.Свойство({_candidate_key(plan.attempt_id)}, КандидатWorker)"),
    ]
    for key, value in _identity(placement_id, plan, plan.attempt_id, plan.previous_root).items():
        lines.append(_guard(f"КандидатWorker.{key} <> {value}"))
    return lines


def build_swap(placement_id: UUID, prepared: PreparedRoot, retain_previous: bool) -> str:
    plan = prepared.plan
    head = prefix(placement_id, "swap_root", plan, plan.attempt_id, plan.previous_root)
    lines = [
        "ТекущийWorker = Неопределено;",
        "УдержанияWorker = Неопределено;",
        "ДобавленWorker = Ложь;",
        "ГотовWorker = Ложь;",
        "Попытка",
        *_prepared_guard(placement_id, plan),
    ]
    current = f"{_CONTEXT}.Свойство({_ACTIVE}, ТекущийWorker)"
    if plan.previous_root:
        lines.extend((
            _guard(f"Не {current}"),
            _guard(f"ТекущийWorker.RootKey <> {literal(plan.previous_root)}"),
            _guard(f"ТекущийWorker.TargetId <> {literal(str(placement_id))}"),
        ))
    else:
        lines.append(_guard(current))
    if retain_previous and plan.previous_root:
        lines.extend((
            f"Если Не {_CONTEXT}.Свойство({_RETAINED}, УдержанияWorker) Тогда",
            "УдержанияWorker = Новый Соответствие;",
            f"{_CONTEXT}.Вставить({_RETAINED}, УдержанияWorker);",
            "КонецЕсли;",
            _guard("УдержанияWorker.Получить(ТекущийWorker.RootKey) <> Неопределено"),
            "ДобавленWorker = Истина;",
            "УдержанияWorker.Вставить(ТекущийWorker.RootKey, ТекущийWorker);",
        ))
    lines.extend((
        "ГотовWorker = Истина;",
        "Исключение",
        "Если ДобавленWorker Тогда",
        "УдержанияWorker.Удалить(ТекущийWorker.RootKey);",
        "КонецЕсли;",
        f'Результат = {literal(head + "rejected")};',
        "КонецПопытки;",
        # From the first active-pointer write on, an exception has an unknown outcome.
        "Если ГотовWorker Тогда",
        f"{_CONTEXT}.Вставить({_ACTIVE}, КандидатWorker);",
        f"{_CONTEXT}.Удалить({_candidate_key(plan.attempt_id)});",
        f'Результат = {literal(head + "confirmed")};',
        "КонецЕсли;",
    ))
    return "\n".join(lines)


def _remove(head: str, guards: list[str], mutation: str) -> str:
    return "\n".join((
        "ГотовWorker = Ложь;",
        "Попытка",
        *guards,
        "ГотовWorker = Истина;",
        "Исключение",
        f'Результат = {literal(head + "rejected")};',
        "КонецПопытки;",
        "Если ГотовWorker Тогда",
        mutation,
        f'Результат = {literal(head + "confirmed")};',
        "КонецЕсли;",
    ))


def build_discard(placement_id: UUID, prepared: PreparedRoot, dispatch_id: UUID) -> str:
    plan = prepared.plan
    return _remove(
        prefix(placement_id, "discard_root", plan, plan.attempt_id, plan.previous_root, dispatch_id),
        _prepared_guard(placement_id, plan),
        f"{_CONTEXT}.Удалить({_candidate_key(plan.attempt_id)});",
    )


def build_release(placement_id: UUID, root: WorkerGeneration, operation_id: UUID, dispatch_id: UUID) -> str:
    key = literal(root.root_key)
    guards = [
        "УдержанияWorker = Неопределено;",
        "ТекущийWorker = Неопределено;",
        _guard(f"Не {_CONTEXT}.Свойство({_RETAINED}, УдержанияWorker)"),
        _guard(f"Не {_CONTEXT}.Свойство({_ACTIVE}, ТекущийWorker)"),
        _guard(f"ТекущийWorker.RootKey = {key}"),
        f"УдаляемыйWorker = УдержанияWorker.Получить({key});",
        _guard("УдаляемыйWorker = Неопределено"),
        _guard(f"УдаляемыйWorker.RootKey <> {key}"),
        _guard(f"УдаляемыйWorker.TargetId <> {literal(str(placement_id))}"),
        _guard(f"УдаляемыйWorker.Generation <> {root.number}"),
        _guard(f"УдаляемыйWorker.ManifestSha256 <> {literal(root.manifest_id)}"),
    ]
    return _remove(
        prefix(placement_id, "release_root", root, operation_id, "", dispatch_id),
        guards, f"УдержанияWorker.Удалить({key});",
    )
