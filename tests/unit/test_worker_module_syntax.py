import pytest
from worker_cases import module

from onec_runtime.bsl.compilation.module.syntax import candidate_names, is_identifier, parse_module
from onec_runtime.bsl.language.parser_target import BslParseError
from onec_runtime.bsl.source.coordinates import SourceSpan


def test_root_call_and_value_survive_projection() -> None:
    text = (
        "Функция М() Возврат 1; КонецФункции\n"
        "Функция Проверка() Возврат М.F() + М().F(); КонецФункции"
    )
    source = module("Проверки", text)
    syntax = parse_module(source)

    assert syntax.source is source
    uses = syntax.methods[1].scope.occurrences
    roles = tuple(use.role for use in uses)
    assert roles == ("value", "call")
    assert tuple(use.span for use in uses) == tuple(
        SourceSpan(start, start + 1) for start in (text.index("М.F"), text.index("М().F"))
    )
    assert candidate_names(syntax) == ("М",)


def test_effective_server_branch() -> None:
    text = (
        "// 🌍\r\n#Если Клиент Тогда\r\nКлиентский.Метод();\r\n#Иначе\r\n"
        "#Если Сервер Тогда\r\n&НаСервере\r\nПроцедура Вызов(Аргумент) Экспорт\r\n"
        "  Серверный.Метод();\r\nКонецПроцедуры\r\n#КонецЕсли\r\n#КонецЕсли"
    )
    source = module("Проверки", text)
    syntax = parse_module(source)
    assert candidate_names(syntax) == ("Серверный",)
    assert syntax.syntax_index.source_sha256 == source.ref.source_sha256
    info, = syntax.syntax_index.methods
    assert (info.name, info.parameters, info.start_line, info.end_line) == (
        "Вызов", ("Аргумент",), 6, 9,
    )
    method, = syntax.methods
    assert method.exported
    start = text.index("Серверный")
    assert method.declaration_offset == method.initializer_offset == start
    use, = method.scope.occurrences
    assert use.span == SourceSpan(start, start + len("Серверный"))


def test_operands_are_roots_but_members_are_not() -> None:
    text = (
        "Процедура P() Перем Объект; "
        "Объект.Поле[Индекс.Ключ()] = Вызов(М.Поле).Член(м.F()); "
        "Запись = Другой; КонецПроцедуры"
    )
    syntax = parse_module(module("Тест", text))
    method, = syntax.methods
    assert tuple((use.name, use.role) for use in method.scope.occurrences) == (
        ("Объект", "value"), ("Индекс", "value"), ("Вызов", "call"),
        ("М", "value"), ("м", "value"), ("Запись", "write"), ("Другой", "value"),
    )
    assert candidate_names(syntax) == ("Индекс", "М", "Запись", "Другой")


def test_invalid_server_statement_keeps_author_offset() -> None:
    text = "#Если Клиент Тогда\r\nX = 0;\r\n#Иначе\r\nA = ;\r\n#КонецЕсли"
    with pytest.raises(BslParseError) as caught:
        parse_module(module("Тест", text))
    offset = text.rindex(";")
    assert caught.value.span == SourceSpan(offset, offset)


@pytest.mark.parametrize("invalid", ["", "1A", "A.B", " А", "Т//", "#", "Если", "Region"])
def test_module_identifier_requires_one_complete_non_keyword(invalid: str) -> None:
    assert not is_identifier(invalid)
    assert is_identifier("_Ёж1")
