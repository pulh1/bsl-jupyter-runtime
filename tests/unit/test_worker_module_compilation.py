import pytest
from worker_cases import module

from onec_runtime.bsl.compilation.module import emission
from onec_runtime.bsl.compilation.module.compiled_module import (
    CompiledModule,
    Dependency,
    ModuleDiagnostic,
    ModuleInfo,
)
from onec_runtime.bsl.compilation.module.emission import compile_module
from onec_runtime.bsl.compilation.module.syntax import parse_module
from onec_runtime.bsl.language.parser_target import PythonParserTarget, parse_raw_module
from onec_runtime.bsl.source.coordinates import SourceSpan
from onec_runtime.bsl.source.mapping import CopyHit, DerivedHit, SyntheticHit


def _compile(text: str, *others: str) -> CompiledModule | ModuleDiagnostic:
    syntax = parse_module(module("Тест", text))
    return compile_module(syntax, tuple(ModuleInfo(name, "server") for name in ("Тест", *others)))


def _span(text: str, needle: str, start: int = 0) -> SourceSpan:
    pos = text.index(needle, start)
    return SourceSpan(pos, pos + len(needle))


def test_module_alias_is_local_to_using_method() -> None:
    call = "Скидки.Процент(Сумма)"
    shadowed = "Функция Другая(Скидки) Экспорт\nВозврат Скидки.Процент(1);\nКонецФункции"
    text = (
        "// 🌍\r\nФункция Цена(Сумма) Экспорт\r\n"
        f"Возврат {call} + {call};\rКонецФункции\n" + shadowed
    )
    compiled = _compile(text, "Скидки")
    assert isinstance(compiled, CompiledModule)
    assert compiled.source.text == text
    field = "__OnecDependency_d53c3d6cc6f5"
    assert compiled.dependencies == (Dependency("Скидки", field),)
    assert compiled.exports == ("Цена", "Другая")
    executable = compiled.executable
    output = executable.text
    assert output.count(f"Перем {field} Экспорт;") == 1
    assert output.count("Перем Скидки;") == 1
    assert output.count(f"Скидки = {field};") == 1
    assert output.endswith(shadowed)
    assert "\r" not in output
    assert output.count(call) == 2
    cursor = origin = 0
    for _ in range(2):
        generated = _span(output, call, cursor)
        original = _span(text, call, origin)
        assert executable.source_map.project(generated).hits == (CopyHit(generated, original),)
        cursor, origin = generated.end, original.end
    for inserted in (field, "Перем Скидки;", f"Скидки = {field};"):
        hit, = executable.source_map.project(_span(output, inserted))
        assert isinstance(hit, SyntheticHit) and hit.anchor is not None
    normalized = _span(output, "\n", output.index("🌍"))
    assert executable.source_map.project(normalized).hits == (
        DerivedHit(normalized, _span(text, "\r\n")),
    )
    lone_cr = _span(output, "\n", cursor)
    assert executable.source_map.project(lone_cr).hits == (
        DerivedHit(lone_cr, _span(text, "\r", origin)),
    )
    parse_raw_module(output, PythonParserTarget.from_generated())


@pytest.mark.parametrize(
    ("expression", "function", "parameter", "expected"),
    [
        ("М.F()", False, "", ("М",)),
        ("М.F() + М.H()", False, "", ("М",)),
        ("М.F()", True, "", ("М",)),
        ("М().F()", True, "", ()),
        ("М.F() + М().F()", True, "", ("М",)),
        ("М.F()", True, "М", ()),
    ],
)
def test_same_name_roles(expression, function, parameter, expected) -> None:
    text = (
        ("Функция М() Возврат 1; КонецФункции\n" if function else "")
        + f"Функция Цена({parameter}) Возврат {expression}; КонецФункции"
    )
    compiled = _compile(text, "М")
    assert isinstance(compiled, CompiledModule)
    dependencies = tuple(d.name for d in compiled.dependencies)
    assert dependencies == expected
    output = compiled.executable.text
    assert output.count("Перем М;") == len(expected)
    assert output.count("М = __OnecDependency_") == len(expected)
    span = _span(output, expression)
    assert compiled.executable.source_map.project(span).hits == (
        CopyHit(span, _span(text, expression)),
    )
    parse_raw_module(output, PythonParserTarget.from_generated())


@pytest.mark.parametrize(
    ("text", "code", "offending"),
    [
        ("// 🌍\r\nX = м.F();", "module_scope_dependency", "м"),
        ("Процедура P() М = 1; КонецПроцедуры", "forbidden_global_write", "М"),
        ("М = 1;", "forbidden_global_write", "М"),
        ("Выполнить(Текст);", "dynamic_execute", "Выполнить(Текст)"),
        (
            'Процедура P() Выполнить("М.F()"); КонецПроцедуры',
            "dynamic_execute", 'Выполнить("М.F()")',
        ),
        (
            "Процедура P() КонецПроцедуры\nФункция p() КонецФункции",
            "ambiguous_module_dependency", "p",
        ),
        (
            "Перем __ONECDEPENDENCY_7B0FF8A2E5FD;\nПроцедура P() М.F(); КонецПроцедуры",
            "ambiguous_module_dependency", "__ONECDEPENDENCY_7B0FF8A2E5FD",
        ),
    ],
)
def test_module_scope_and_collisions(text, code, offending) -> None:
    assert _compile(text, "М") == ModuleDiagnostic(
        code, module("Тест", text).ref, _span(text, offending)
    )


def test_two_generated_fields_cannot_share_one_name(monkeypatch) -> None:
    monkeypatch.setattr(emission, "dependency_export_name", lambda name: "__OnecDependency_forced")
    text = "Процедура P() А.F(); Б.F(); КонецПроцедуры"
    result = _compile(text, "А", "Б")
    assert result == ModuleDiagnostic(
        "ambiguous_module_dependency", module("Тест", text).ref, _span(text, "Б")
    )


def test_self_and_member_writes_depend_on_receivers() -> None:
    text = (
        "Процедура P() тест.F(); м.Свойство = М.Значение; КонецПроцедуры\n"
        "Процедура Q() М.F(); КонецПроцедуры"
    )
    compiled = _compile(text, "М")
    assert isinstance(compiled, CompiledModule)
    assert tuple(d.name for d in compiled.dependencies) == ("М", "Тест")
    assert compiled.executable.text.count("Перем М;") == 2
    assert compiled.executable.text.count("Перем Тест;") == 1
    assert compiled.executable.text.count(" Экспорт;") == 2


def test_platform_properties_are_not_module_references() -> None:
    text = "Функция P() Возврат Метаданные.Имя + РежимЗаписиДокумента.Запись; КонецФункции"
    compiled = _compile(text, "Метаданные", "РежимЗаписиДокумента")
    assert isinstance(compiled, CompiledModule)
    assert compiled.dependencies == ()
    assert compiled.executable.text == text


def test_lexical_bindings_and_implicit_locals() -> None:
    text = (
        "Перем А;\nФункция P(Б)\nПерем В;\n"
        "Для Каждого Г Из Д Цикл Г.F(); КонецЦикла;\n"
        "Ж = Поле.Значение; ж = 1; В = А.F() + Б.F();\n"
        "Возврат В.F() + Ж.F() + З.F();\nКонецФункции\nЗ = 1;"
    )
    compiled = _compile(text, "А", "Б", "В", "Г")
    assert isinstance(compiled, CompiledModule)
    assert compiled.dependencies == ()
    output = compiled.executable.text
    assert output.count("Перем Ж;") == 1
    assert output.count("Перем З;") == 1
    assert output.index("Перем З;") < output.index("Функция P") < output.index("Перем Ж;")
    parse_raw_module(output, PythonParserTarget.from_generated())


def test_assignment_after_declarations_preserves_comments_and_directives() -> None:
    text = (
        "#Если Сервер Тогда\r\nПроцедура P() // вход\r"
        "  Перем Число; // локальная\r\n#Область Расчет\r\n"
        "  Число = М.F();\r\n#КонецОбласти\r\nКонецПроцедуры\r#КонецЕсли"
    )
    compiled = _compile(text, "М")
    assert isinstance(compiled, CompiledModule)
    output = compiled.executable.text
    assert (
        output.index("Перем М;") < output.index("Перем Число;")
        < output.index("М = __Onec") < output.index("Число = М.F()")
    )
    assert "// вход\n" in output
    assert "// локальная\n#Область" in output
    assert "\r" not in output
    parse_raw_module(output, PythonParserTarget.from_generated())
