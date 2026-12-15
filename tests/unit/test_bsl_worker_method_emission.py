import pytest

from onec_runtime.bsl.compilation.cell.compiled_cell import CompilationDiagnostic
from onec_runtime.bsl.compilation.cell.emission import emit_method
from onec_runtime.bsl.compilation.cell.semantics import analyze_cell
from onec_runtime.bsl.compilation.cell.syntax import parse_cell
from onec_runtime.bsl.language.lexer import tokenize
from onec_runtime.bsl.language.parser_target import PythonParserTarget
from onec_runtime.bsl.source.artifacts import (
    OriginalSource,
    SourceRef,
    SourceUnitKind,
    source_sha256,
)
from onec_runtime.bsl.source.coordinates import Boundary, SourceSpan
from onec_runtime.bsl.source.mapping import CopyHit, DerivedHit, SyntheticHit


def method(text):
    original = OriginalSource(
        SourceRef(SourceUnitKind.NOTEBOOK_CELL, "test", 1, source_sha256(text)), text
    )
    parsed = parse_cell(original, PythonParserTarget.from_generated())
    part = next(p for p in parsed.items if p.declaration is not None)
    analysis = analyze_cell(parsed)
    assert not isinstance(analysis, CompilationDiagnostic), analysis.code
    return emit_method(parsed, part, analysis)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "Процедура P(Код) Если Флаг Тогда Выполнить Код; КонецЕсли; КонецПроцедуры",
            "Выполнить Код;",
        ),
        (
            "Function F(Code) Try Execute(Code); Except Return 0; EndTry; "
            "Return 1; EndFunction",
            "Execute(Code);",
        ),
        ("Procedure P(Code) Execute Code; EndProcedure", "Execute Code;"),
        (
            'Процедура P() Выполнить("КонтекстОтладки.Код=1; Сообщить(А);"); КонецПроцедуры',
            'Выполнить("КонтекстОтладки.Код=1; Сообщить(А);");',
        ),
        (
            "Процедура P() Выполнить Код; КонецПроцедуры",
            'Выполнить ?(__Jupyter1C_Переменные.Свойство("Код"), '
            '__Jupyter1C_Переменные.Код, __Jupyter1C_ГлобальныйКонтекст("Код"));',
        ),
    ],
)
def test_execute_in_method_emits_a_complete_module(source, expected):
    artifact = method(source).executable
    assert expected in artifact.text
    PythonParserTarget.from_generated().parse_tokens_ast(tokenize(artifact.text), "Модуль")


def test_free_root_local_and_native_branch():
    result = method("Функция F() Возврат Ставка; КонецФункции")
    assert "F() Экспорт" in result.executable.text
    assert (
        '?(__Jupyter1C_Переменные.Свойство("Ставка"), __Jupyter1C_Переменные.Ставка, __Jupyter1C_ГлобальныйКонтекст("Ставка"))'
        in result.executable.text
    )
    result = method("Функция F(Ставка) Возврат Ставка; КонецФункции")
    assert "Возврат Ставка;" in result.executable.text
    result = method("Процедура F() Ставка=1; Изменить(Ставка); КонецПроцедуры")
    assert "Ставка=1; Изменить(Ставка);" in result.executable.text
    result = method("Процедура F() Изменить(R[I()]); КонецПроцедуры")
    assert '__Jupyter1C_ПолучитьКорень("R")[I()]' in result.executable.text


def test_normalized_method_maps_to_full_original():
    text = "X=1;\rФункция F()\rВозврат Ставка;\rКонецФункции"
    result = method(text)
    assert result.source.text == text
    assert "\r" not in result.executable.text
    assert result.executable.source_map.input_length == len(text)
    start = result.executable.text.index(".Ставка") + 1
    query = SourceSpan(start, start + 6)
    assert result.executable.source_map.project(query).hits == (
        CopyHit(query, SourceSpan(25, 31)),
    )


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
def test_method_line_endings_preserve_original_offsets_and_local_eof(ending):
    header = "Функция F() Экспорт"
    text = "X=1;\n" + header + ending + "Возврат 1;\nКонецФункции; Y=2;"
    result = method(text)
    artifact = result.executable
    assert result.source.text == text
    assert artifact.text == header + "\nВозврат 1;\nКонецФункции"
    mapping = artifact.source_map
    assert mapping.input_length == len(text)
    assert mapping.output_length == len(artifact.text)
    newline = SourceSpan(len(header), len(header) + 1)
    after = text.index("Возврат")
    origin = SourceSpan(after - 1, after)
    expected = (
        DerivedHit(newline, origin) if ending == "\r" else CopyHit(newline, origin)
    )
    assert mapping.project(newline).hits == (expected,)
    assert mapping.candidates(origin) == (expected,)
    if ending == "\r\n":
        assert mapping.candidates(SourceSpan(after - 2, after - 1)) == ()
    following = SourceSpan(newline.end, newline.end + 1)
    assert mapping.project(following).hits == (
        CopyHit(following, SourceSpan(after, after + 1)),
    )
    eof = Boundary(len(artifact.text), "left")
    assert mapping.project(eof).hits == (
        CopyHit(eof, Boundary(text.index("; Y"), "left")),
    )
    assert not mapping.project(Boundary(len(artifact.text), "right"))


def test_generated_module_accepts_statement_write_and_handler():
    header = (
        "Перем __Jupyter1C_Переменные;\n"
        "Функция __Jupyter1C_ГлобальныйКонтекст(Имя) Возврат Неопределено; КонецФункции\n"
        "Функция __Jupyter1C_ПолучитьКорень(Имя) Возврат Неопределено; КонецФункции\n"
        "Функция __Jupyter1C_ПолучитьПолучатель(Имя) Возврат Неопределено; КонецФункции\n"
    )
    for operator in (
        "R.Метод();",
        "R.Поле=V();",
        "ДобавитьОбработчик Источник.Событие, R.Принять;",
        "УдалитьОбработчик Источник.Событие, R.Принять;",
    ):
        result = method("Процедура F() " + operator + " КонецПроцедуры")
        if "Принять" in operator:
            assert ".Принять;" in result.executable.text
            assert ".Принять()" not in result.executable.text
        PythonParserTarget.from_generated().parse_tokens_ast(
            tokenize(header + result.executable.text), "Модуль"
        )


def test_compact_method_header_keeps_export_and_author_call():
    parser = PythonParserTarget.from_generated()
    for source in (
        "Процедура P()КонецПроцедуры",
        "Процедура P()DoWork();КонецПроцедуры",
    ):
        result = method(source).executable
        root = parser.parse_tokens_ast(tokenize(result.text), "Модуль")
        declaration = root.Elements.Items[0].Declaration
        assert declaration.Export and declaration.Name == "P"
        if "DoWork" in source:
            call = declaration.Body.Code.Items[0].Head.Head
            assert call.Callee.Name == "DoWork" and call.Arguments is not None
            start = result.text.index("DoWork")
            query = SourceSpan(start, start + 6)
            assert result.source_map.project(query).hits == (
                CopyHit(query, SourceSpan(13, 19)),
            )


def test_export_insertion_precedes_message_replacement_at_same_position():
    source = 'Процедура P(&Ключ(")") Знач X=1)mEsSaGe(X);КонецПроцедуры'
    artifact = method(source).executable
    assert artifact.text == (
        'Процедура P(&Ключ(")") Знач X=1) Экспорт __Jupyter1C_Сообщить(X);КонецПроцедуры'
    )
    name = source.index("mEsSaGe")
    export = SourceSpan(name, name + len(" Экспорт "))
    message = SourceSpan(export.end, export.end + len("__Jupyter1C_Сообщить"))
    assert artifact.source_map.project(export).hits == (
        SyntheticHit(export, Boundary(name, "left")),
    )
    expected = SyntheticHit(message, SourceSpan(name, name + 7))
    assert artifact.source_map.project(message).hits == (expected,)
    assert artifact.source_map.candidates(SourceSpan(name, name + 7)) == (expected,)
    PythonParserTarget.from_generated().parse_tokens_ast(
        tokenize(artifact.text), "Модуль"
    )


@pytest.mark.parametrize("operator", ["ДобавитьОбработчик", "УдалитьОбработчик"])
def test_event_and_computed_handler_keep_distinct_lookup_contexts(operator):
    source = (
        f"Процедура P() {operator} Новый Класс(R.Поле).Событие, (H); "
        f"{operator} F(R.Поле).Событие, R[I()].Принять; КонецПроцедуры"
    )
    artifact = method(source).executable
    assert (
        'Новый Класс(__Jupyter1C_ПолучитьКорень("R").Поле).Событие, (H);'
        in artifact.text
    )
    assert 'F(?(__Jupyter1C_Переменные.Свойство("R")' in artifact.text
    assert 'Событие, __Jupyter1C_ПолучитьКорень("R")[I()].Принять;' in artifact.text
    PythonParserTarget.from_generated().parse_tokens_ast(
        tokenize(artifact.text), "Модуль"
    )


def test_grouped_worker_value_uses_root_helper_before_outer_postfix():
    for suffix in ("[I()]", ".Поле", "[I()].Поле"):
        source = "Функция P() Возврат ((R))" + suffix + "; КонецФункции"
        artifact = method(source).executable
        PythonParserTarget.from_generated().parse_tokens_ast(
            tokenize(artifact.text), "Модуль"
        )
        assert '((__Jupyter1C_ПолучитьКорень("R")))' + suffix in artifact.text
        generated = artifact.text.index(suffix)
        origin = source.index(suffix)
        query = SourceSpan(generated, generated + len(suffix))
        assert artifact.source_map.project(query).hits == (
            CopyHit(query, SourceSpan(origin, origin + len(suffix))),
        )


@pytest.mark.parametrize(
    ("head", "helper"),
    [("(H).G", "ПолучитьКорень"), ("H.G", "ПолучитьПолучатель")],
)
def test_handler_receiver_and_nested_index_use_separate_roots(head, helper):
    source = (
        "X=1;\r\nПроцедура P() "
        f"ДобавитьОбработчик F(R.A).Evt, {head}(T.B[I(U.C)]); КонецПроцедуры"
    )
    artifact = method(source).executable
    PythonParserTarget.from_generated().parse_tokens_ast(tokenize(artifact.text), "Модуль")
    replacement = f'__Jupyter1C_{helper}("H")'
    assert '__Jupyter1C_ПолучитьКорень("T").B[I(' in artifact.text
    assert 'Свойство("R")' in artifact.text and 'Свойство("U")' in artifact.text
    start = artifact.text.index(replacement)
    generated = SourceSpan(start, start + len(replacement))
    origin = SourceSpan(source.index("H"), source.index("H") + 1)
    assert artifact.source_map.project(generated).hits == (SyntheticHit(generated, origin),)
    suffix = ").G(" if head == "(H).G" else ".G("
    tail = SourceSpan(generated.end, generated.end + len(suffix))
    assert artifact.text[tail.start : tail.end] == suffix
    assert artifact.source_map.project(tail).hits == (
        CopyHit(tail, SourceSpan(origin.end, origin.end + len(suffix))),
    )


def test_grouped_receiver_does_not_change_lookup_inside_call_arguments():
    source = "Функция P() Возврат (F(R))[I()]; КонецФункции"
    artifact = method(source).executable
    PythonParserTarget.from_generated().parse_tokens_ast(
        tokenize(artifact.text), "Модуль"
    )
    assert 'F(?(__Jupyter1C_Переменные.Свойство("R")' in artifact.text
    assert '__Jupyter1C_ПолучитьКорень("R")' not in artifact.text
    assert artifact.text.count("I()") == 1


def test_raise_continuation_only_applies_to_grouped_receiver():
    source = (
        "Процедура P() ВызватьИсключение (R)[I()] + G(Y); "
        "ВызватьИсключение (F(R))[I()] + G(Y); КонецПроцедуры"
    )
    artifact = method(source).executable
    assert (
        'ВызватьИсключение (__Jupyter1C_ПолучитьКорень("R"))[I()] + G(' in artifact.text
    )
    assert (
        'ВызватьИсключение (F(?(__Jupyter1C_Переменные.Свойство("R")' in artifact.text
    )
    assert artifact.text.count('Свойство("Y")') == 2
    assert artifact.text.count("I()") == 2
    PythonParserTarget.from_generated().parse_tokens_ast(
        tokenize(artifact.text), "Модуль"
    )


def test_overload_only_qualified_call():
    cases = (
        ("Возврат М;", "__Jupyter1C_ГлобальныйКонтекст"),
        ("Возврат М[К].F();", "__Jupyter1C_ПолучитьКорень"),
        ("Возврат М.F();", "__Jupyter1C_ПолучитьПолучатель"),
        ("Возврат М.F()[I()];", "__Jupyter1C_ПолучитьПолучатель"),
        ("Возврат (М.F())[I()];", "__Jupyter1C_ПолучитьПолучатель"),
        ("Возврат (М).F();", "__Jupyter1C_ПолучитьКорень"),
        ("Возврат (М.Поле).F();", "__Jupyter1C_ПолучитьКорень"),
    )
    for code, helper in cases:
        generated = method("Функция P() " + code + " КонецФункции").executable.text
        assert helper + '("М")' in generated
        if helper != "__Jupyter1C_ПолучитьПолучатель":
            assert '__Jupyter1C_ПолучитьПолучатель("М")' not in generated


def test_method_actuals_and_expression_forms_parse_without_losing_nested_calls():
    for code in (
        "Изменить(R[I()]);",
        "R[I()]=V();",
        "P(First(),R[I()]);",
        "Если Флаг И Проверить(R[I()]) Тогда P(); КонецЕсли;",
        "Сообщить(F(),G());",
        "Сообщить(,F());",
        "R.Message(F());",
    ):
        result = method("Процедура Q() " + code + " КонецПроцедуры")
        PythonParserTarget.from_generated().parse_tokens_ast(
            tokenize(result.executable.text), "Модуль"
        )
        for identifier in ("First()", "I()", "V()", "F()", "G()"):
            assert result.executable.text.count(identifier) == code.count(identifier)


def test_generated_actuals_stay_in_argument_index_and_conditional_branch():
    source = (
        "Процедура Q() P(First(),R[I()]); R[J()]=V(); "
        "Если Флаг И Проверить(R[K()]) Тогда P(A()); Иначе P(B()); КонецЕсли; КонецПроцедуры"
    )
    artifact = method(source).executable
    ast = PythonParserTarget.from_generated().parse_tokens_ast(
        tokenize(artifact.text), "Модуль"
    )
    block = ast.Elements.Items[0].Declaration.Body.Code

    def indexed(root, indexes, index):
        assert root.Callee.Name == "__Jupyter1C_ПолучитьКорень"
        assert len(indexes) == 1
        call = indexes[0].Index.Root
        assert call.Callee.Name == index and call.Arguments is not None

    invocation, assignment, branch = block.Items
    call = invocation.Head.Head
    first, second = call.Arguments.Items
    assert call.Callee.Name == "P"
    assert first.Root.Callee.Name == "First" and first.Root.Arguments is not None
    indexed(second.Root, second.Postfix, "I")
    indexed(assignment.Head.Head, assignment.Head.Indexes, "J")
    assert assignment.Head.Value.Root.Callee.Name == "V"
    assert branch.Condition.Operator == "И"
    check = branch.Condition.Right.Root
    assert check.Callee.Name == "Проверить"
    arg = check.Arguments.Items[0]
    indexed(arg.Root, arg.Postfix, "K")
    then_call = branch.Then.Items[0].Head.Head
    else_call = branch.Else.Body.Items[0].Head.Head
    assert then_call.Arguments.Items[0].Root.Callee.Name == "A"
    assert else_call.Arguments.Items[0].Root.Callee.Name == "B"


def test_emission_does_not_rescan_all_tokens_for_each_method():
    from dataclasses import replace

    text = "\n".join(f"Процедура P{i}() F(); КонецПроцедуры" for i in range(12))
    original = OriginalSource(
        SourceRef(SourceUnitKind.NOTEBOOK_CELL, "test", 1, source_sha256(text)), text
    )
    parsed = parse_cell(original, PythonParserTarget.from_generated())
    analysis = analyze_cell(parsed)
    scans = []

    class WatchedTokens(tuple):
        def __iter__(self):
            scans.append(1)
            return super().__iter__()

    parsed = replace(parsed, tokens=WatchedTokens(parsed.tokens))
    declarations = [emit_method(parsed, part, analysis) for part in parsed.items]
    assert len(declarations) == 12
    assert scans == []


def test_lookup_of_method_and_member_names_does_not_copy_call_arguments():
    from dataclasses import replace

    count = 200
    source = (
        "Процедура P() R. // before name\rR // before arguments\n("
        + "A," * count
        + "B); КонецПроцедуры"
    )
    original = OriginalSource(
        SourceRef(SourceUnitKind.NOTEBOOK_CELL, "test", 1, source_sha256(source)),
        source,
    )
    parsed = parse_cell(original, PythonParserTarget.from_generated())

    class WatchedTokens(tuple):
        def __getitem__(self, key):
            result = super().__getitem__(key)
            if isinstance(key, slice):
                assert len(result) < count
            return result

    parsed = replace(parsed, tokens=WatchedTokens(parsed.tokens))
    analysis = analyze_cell(parsed)
    first = analysis.accesses[0][0]
    assert first.call_head.path == ("R", "R")
    artifact = emit_method(parsed, parsed.items[0], analysis).executable
    assert (
        '__Jupyter1C_ПолучитьПолучатель("R"). // before name\nR // before arguments\n('
        in artifact.text
    )
