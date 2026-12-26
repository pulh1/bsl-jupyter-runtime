import pytest

from onec_runtime.bsl.compilation.cell.syntax import parse_cell
from onec_runtime.bsl.language.lexer import is_identifier, tokenize
from onec_runtime.bsl.language.parser_target import PythonParserTarget, BslParseError, parse_raw_module
from onec_runtime.bsl.source.coordinates import LineIndex, SourceSpan


def test_identifier_spelling_depends_on_position():
    assert is_identifier("Область")
    assert is_identifier("_Ёж1")
    assert not is_identifier("Если")
    assert is_identifier("Если", after_dot=True)
    for invalid in ("", "1A", " A", "X.Y", "X()", "X//", "#Region", "X\n"):
        assert not is_identifier(invalid)
        assert not is_identifier(invalid, after_dot=True)


@pytest.mark.parametrize("eol", ["\n","\r\n","\r"])
def test_line_endings_after_comment(eol):
    source = "//x"+eol+"Y=1;"
    tokens = tokenize(source)
    assert tokens[0].text == "Y"
    assert (tokens[0].start,tokens[0].end) == (3+len(eol),4+len(eol))
    assert tokens[0].span == SourceSpan(3 + len(eol), 4 + len(eol))
    assert LineIndex(source).offset_to_line_column(tokens[0].start) == (2,1)
    PythonParserTarget.from_generated().parse_tokens_ast(tokens,"ЯчейкаНоутбука")
    with pytest.raises(BslParseError) as error:
        PythonParserTarget.from_generated().parse_tokens_ast(tokenize("//x"+eol+"Y=;"), "ЯчейкаНоутбука")
    assert LineIndex("//x"+eol+"Y=;").offset_to_line_column(error.value.span.start)[0] == 2


@pytest.mark.parametrize("eol", ["\n","\r\n","\r"])
def test_physical_comment_boundaries(eol):
    source = "// A\u2028#Если Неопределено\u2029xyz"+eol+"Y=1;"
    assert [t.text for t in tokenize(source)] == ["Y","=","1",";"]
    assert tokenize('X="//";')[2].text == '"//"'


@pytest.mark.parametrize("eol", ["\n", "\r\n", "\r"])
def test_raw_module_preserves_offsets_and_tokens_with_indented_directives(eol):
    source = eol.join((
        " \t#Область X", "Процедура P()", "КонецПроцедуры", "  #КонецОбласти",
    ))
    root, tokens = parse_raw_module(source, PythonParserTarget.from_generated())
    (method,) = root.Elements.Items

    assert method.Declaration.Name == "P"
    assert method.span.start == source.index("Процедура")
    assert tokens == tuple(tokenize(source))
    assert [token.start for token in tokens if token.type == "#"] == [
        source.index("#"), source.rindex("#"),
    ]


@pytest.mark.parametrize("eol", ["\n", "\r\n", "\r"])
def test_raw_directive_cannot_consume_the_next_physical_line(eol):
    prefix = '  #Использовать "Общий'
    source = eol.join((prefix, "Процедура П() КонецПроцедуры", '//"', "Р();"))
    with pytest.raises(BslParseError) as error:
        parse_raw_module(source, PythonParserTarget.from_generated())
    assert error.value.code == "invalid_directive"
    assert error.value.span == SourceSpan(len(prefix), len(prefix))


@pytest.mark.parametrize("eol", ["\n", "\r\n", "\r"])
def test_raw_module_keeps_multiline_strings_outside_directives(eol):
    literal = f'"Первая{eol}|Вторая"'
    source = f'#Use "Lib"{eol}А = {literal};'
    _, tokens = parse_raw_module(source, PythonParserTarget.from_generated())
    assert [t.text for t in tokens if t.type == "STRING"] == ['"Lib"', literal]


def test_raw_module_only_looks_up_line_positions_for_hash_tokens(monkeypatch):
    from onec_runtime.bsl.language import parser_target

    source = "  #Область X\nПроцедура P()\nX=1;\nКонецПроцедуры\n  #КонецОбласти"
    offsets = []
    ranges = []

    class WatchedLineIndex(LineIndex):
        def offset_to_line_column(self, offset):
            offsets.append(offset)
            return super().offset_to_line_column(offset)

        def line_range(self, line):
            ranges.append(line)
            return super().line_range(line)

    monkeypatch.setattr(parser_target, "LineIndex", WatchedLineIndex)
    parse_raw_module(source, PythonParserTarget.from_generated())

    assert offsets == [source.index("#"), source.rindex("#")]
    assert ranges == [1, 5]


def test_raw_module_keeps_nonleading_hash_in_the_module_stream():
    source = "X=1; #Область X"
    with pytest.raises(BslParseError) as error:
        parse_raw_module(source, PythonParserTarget.from_generated())

    assert error.value.code == "unexpected_token"
    assert error.value.span == SourceSpan(5, 5)


def test_raw_module_validates_indented_directive():
    directive = " \t#Область"
    source = directive + "\nПроцедура P() КонецПроцедуры"
    with pytest.raises(BslParseError) as error:
        parse_raw_module(source, PythonParserTarget.from_generated())

    assert error.value.code == "unexpected_token"
    assert error.value.span == SourceSpan(len(directive), len(directive))


def test_raw_module_eof_error_stops_at_last_token_before_comment():
    with pytest.raises(BslParseError) as error:
        parse_raw_module("F( // хвост", PythonParserTarget.from_generated())

    assert error.value.code == "unexpected_token"
    assert error.value.span == SourceSpan(2, 2)


def test_empty_cr_line_does_not_include_next_operator():
    assert LineIndex("\rX=1;").line_range(1) == SourceSpan(0,1)


@pytest.mark.parametrize("operator", ["=", "<>", "<", "<=", ">", ">="])
def test_comparison_operator_survives_in_expressions_and_raise_tails(operator):
    parser = PythonParserTarget.from_generated()
    expression = f"А {operator} Б"
    value = parser.parse_tokens_ast(tokenize(expression), "ОтдельноеВыражение")
    assert type(value).__name__ == "BinaryExpression"
    assert value.Operator == operator
    assert (value.Left.Root.Name, value.Right.Root.Name) == ("А", "Б")
    assert value.span == SourceSpan(0, len(expression))
    for operand in ("А", "(А)"):
        statement = f"ВызватьИсключение {operand} {operator} Б"
        raised = parser.parse_tokens_ast(tokenize(statement), "ОтдельнаяИнструкция")
        tail = raised.Parameters.Tail
        assert tail.ComparisonOperators == (operator,)
        assert tail.ComparisonOperands[0].Root.Name == "Б"
        assert statement[tail.span.start : tail.span.end] == f"{operator} Б"


def test_binary_operators_preserve_precedence_left_associativity_and_spans():
    source = "А - Б - В * Г > Д И НЕ Е ИЛИ Ж"
    tree = PythonParserTarget.from_generated().parse_tokens_ast(
        tokenize(source), "ОтдельноеВыражение"
    )
    assert tree.Operator == "ИЛИ" and tree.Right.Root.Name == "Ж"
    conjunction = tree.Left
    assert conjunction.Operator == "И"
    assert conjunction.Right.Operators == ("НЕ",)
    assert conjunction.Right.Value.Root.Name == "Е"
    comparison = conjunction.Left
    assert comparison.Operator == ">" and comparison.Right.Root.Name == "Д"
    diff = comparison.Left
    assert diff.Operator == diff.Left.Operator == "-"
    assert (diff.Left.Left.Root.Name, diff.Left.Right.Root.Name) == ("А", "Б")
    assert diff.Right.Operator == "*"
    assert (diff.Right.Left.Root.Name, diff.Right.Right.Root.Name) == ("В", "Г")
    assert source[diff.Left.span.start : diff.Left.span.end] == "А - Б"
    assert source[diff.Right.span.start : diff.Right.span.end] == "В * Г"
    assert tree.span == SourceSpan(0, len(source))


def test_flat_module_preserves_separators_and_mixed_item_order():
    source = (
        ";;Процедура P() ;;; КонецПроцедуры Функция F() Возврат X КонецФункции "
        "А=1;;;Процедура Q() КонецПроцедуры Б=2;;"
    )
    parser = PythonParserTarget.from_generated()
    for entry in ("Модуль", "ЯчейкаНоутбука"):
        items = parser.parse_tokens_ast(tokenize(source), entry).Elements.Items
        p, f, a, q, b = items
        assert [item.Declaration.Name for item in (p, f, q)] == ["P", "F", "Q"]
        assert p.Declaration.Body.Code.Items == ()
        assert f.Declaration.Body.Code.Items[0].Value.Root.Name == "X"
        assert [stmt.Head.Head.Name for stmt in (a, b)] == ["А", "Б"]
        with pytest.raises(BslParseError):
            parser.parse_tokens_ast(tokenize("А=1 Процедура Q() КонецПроцедуры"), entry)


@pytest.mark.parametrize(
    ("source", "offset"),
    [("A B", 2), ("Объект.Поле Третье", 12), ("Для ;", 4), ("F( // хвост", 2)],
)
def test_cell_error_points_to_failing_token_or_eof(source, offset):
    with pytest.raises(BslParseError) as error:
        PythonParserTarget.from_generated().parse_tokens_ast(
            tokenize(source), "ЯчейкаНоутбука"
        )
    assert error.value.span == SourceSpan(offset, offset)


def test_read_and_empty_call_have_distinct_shapes():
    parser = PythonParserTarget.from_generated()
    read = parser.parse_tokens_ast(tokenize("F"), "ОтдельноеВыражение")
    call = parser.parse_tokens_ast(tokenize("F()"), "ОтдельноеВыражение")
    assert read.Root.Name == call.Root.Callee.Name == "F"
    assert type(read.Root).__name__ == "NameRef"
    assert type(call.Root).__name__ == "MethodCall"
    assert read.Root.span == call.Root.Callee.span == SourceSpan(0, 1)
    assert call.Root.Arguments.Items == ()
    assert call.Root.Arguments.span == SourceSpan(1, 3)


@pytest.mark.parametrize("entry", ["Модуль", "БлокНоутбука", "ЯчейкаНоутбука"])
@pytest.mark.parametrize(
    ("source", "invalid"),
    [
        ("С.С;", ";"),
        ("ПолучитьОбъект().Свойство;", ";"),
        ("ПолучитьМассив()[0];", ";"),
        ("Объект.Метод().Поле;", ";"),
        ("С.С.С().С.С.С() = 1;", "="),
        ("С.С.С().С.С.С = 1;", None),
        ("С.С.С().С.С.С();", None),
        ("С.С()[Индекс()] = Значение;", None),
        ("С[0].Метод();", None),
        ("Х = (С);", None),
        ("Если (С) Тогда КонецЕсли;", None),
        ("Х = (С).Метод();", "."),
        ("Х = (С)[0];", "["),
        ("Х = ?(1=1, П, 2).Поле;", None),
        ("Х = (?(1=1, П, 2)).Поле;", "."),
        ("Ст = (Новый Структура);", None),
        ("Х = (Новый Структура).Поле;", "."),
        ("(Новый Структура).Поле;", "("),
        ("Х = Новый К();", None),
        ("Х = Новый К().Поле;", "."),
        ("Ст = Новый (Структура()).Поле;", "."),
        ("ВызватьИсключение Новый К().Поле;", "."),
        ("ВызватьИсключение ?(1=1, П, 2).Поле;", None),
        ("ДобавитьОбработчик X.Событие, (С).Принять;", ".Принять"),
        ("УдалитьОбработчик X.Событие, (С).Принять;", ".Принять"),
        ("НЕ А = Б;", "НЕ"),
        ("А = НЕ Б;", None),
        ("Х = А = НЕ Б;", "НЕ"),
        ("Х = А + НЕ Б;", "НЕ"),
        ("Х = -НЕ А;", "НЕ"),
    ],
)
def test_strict_statement_reports_the_first_invalid_token(source, invalid, entry):
    parser = PythonParserTarget.from_generated()
    if invalid is None:
        parser.parse_tokens_ast(tokenize(source), entry)
        return
    with pytest.raises(BslParseError) as error:
        parser.parse_tokens_ast(tokenize(source), entry)
    offset = source.index(invalid)
    assert error.value.code == "unexpected_token"
    assert error.value.span == SourceSpan(offset, offset)


def test_not_binds_after_comparison_and_before_and_in_expressions_and_raise():
    parser = PythonParserTarget.from_generated()
    source = "НЕ А = Б И НЕ В < Г ИЛИ Д"
    tree = parser.parse_tokens_ast(tokenize(source), "ОтдельноеВыражение")
    assert tree.Operator == "ИЛИ" and tree.Left.Operator == "И"
    first, second = tree.Left.Left, tree.Left.Right
    assert first.Operators == second.Operators == ("НЕ",)
    assert first.Value.Operator == "=" and second.Value.Operator == "<"
    assert first.span == SourceSpan(0, len("НЕ А = Б"))
    assert first.Value.span == SourceSpan(3, len("НЕ А = Б"))

    for prefix in ("НЕ А = Б", "(А)", "А"):
        statement = f"ВызватьИсключение {prefix} И НЕ В < Г ИЛИ Д"
        params = parser.parse_tokens_ast(tokenize(statement), "ОтдельнаяИнструкция").Parameters
        if prefix.startswith("НЕ"):
            assert params.Primary.Operators == ("НЕ",)
            assert params.Primary.Value.Operator == "="
        (operand,) = params.Tail.AndOperands
        assert operand.Operators == ("НЕ",) and operand.Value.Operator == "<"
        assert params.Tail.OrOperands[0].Root.Name == "Д"


def test_repeated_not_has_one_node_and_no_recursion_per_prefix():
    source = "НЕ " * 10_000 + "А = Б"
    node = PythonParserTarget.from_generated().parse_tokens_ast(
        tokenize(source), "ОтдельноеВыражение"
    )
    assert node.Operators == ("НЕ",) * 10_000
    assert node.Value.Operator == "="
    assert node.span == SourceSpan(0, len(source))


@pytest.mark.parametrize(
    ("source", "omitted"),
    [
        ("F()", ()),
        ("F(,X)", (True, False)),
        ("F(,)", (True, True)),
        ("F(, ,)", (True, True, True)),
        ("F(X,)", (False, True)),
        ("F(X,,Y)", (False, True, False)),
    ],
)
def test_argument_slots_preserve_original_positions(source, omitted):
    ast = PythonParserTarget.from_generated().parse_tokens_ast(
        tokenize(source), "ЯчейкаНоутбука"
    )
    items = ast.Elements.Items[0].Head.Head.Arguments.Items
    assert tuple(type(item).__name__ == "OmittedArgument" for item in items) == omitted
    for item in items:
        if type(item).__name__ == "OmittedArgument":
            assert item.span.start == item.span.end
            assert source[item.span.start] in ",)"


def test_nested_for_spans_include_opening_keyword():
    source="Для I=1 По 2 Цикл Для Каждого X Из R Цикл F(X); КонецЦикла; КонецЦикла;"
    parsed = parse_cell(_original(source), PythonParserTarget.from_generated())
    assert parsed.items[0].extent == SourceSpan(0, len(source))
    outer=parsed.items[0].node
    assert type(outer).__name__=="ForStatement"
    assert type(outer.Header).__name__ == "ForRangeHeader"
    assert source[outer.Header.span.start : outer.Header.span.end] == "I=1 По 2"
    assert source[outer.span.start:outer.span.end].startswith("Для I")
    (inner,) = outer.Body.Items
    assert type(inner).__name__=="ForStatement"
    assert type(inner.Header).__name__ == "ForEachHeader"
    assert source[inner.Header.span.start : inner.Header.span.end] == "Каждого X Из R"
    assert source[inner.span.start:inner.span.end]=="Для Каждого X Из R Цикл F(X); КонецЦикла"


def _original(text):
    from onec_runtime.bsl.source.artifacts import (
        OriginalSource,
        SourceRef,
        SourceUnitKind,
        source_sha256,
    )
    return OriginalSource(SourceRef(SourceUnitKind.NOTEBOOK_CELL,"synthetic",1,source_sha256(text)),text)


def test_parse_once_and_partition(monkeypatch):
    import onec_runtime.bsl.compilation.cell.syntax as syntax
    parser=PythonParserTarget.from_generated()
    calls=[]
    real_tokenize=syntax.tokenize
    real_parse=parser.parse_tokens_ast
    def tokenize_once(text):
        calls.append("tokenize")
        return real_tokenize(text)
    def parse_once(tokens, entrypoint):
        calls.append(entrypoint)
        return real_parse(tokens,entrypoint)
    monkeypatch.setattr(syntax,"tokenize",tokenize_once)
    monkeypatch.setattr(parser,"parse_tokens_ast",parse_once)
    source=_original("X=F();\nФункция F() Возврат 1; КонецФункции;\nX=F();")
    parsed=syntax.parse_cell(source,parser)
    assert calls==["tokenize","ЯчейкаНоутбука"]
    assert parsed.source is source
    assert tuple(type(p.node).__name__ for p in parsed.items)==("SimpleStatement","Method","SimpleStatement")
    assert tuple(part.ordinal for part in parsed.items) == (0, 1, 2)
    assert tuple(source.text[p.extent.start:p.extent.end] for p in parsed.items) == (
        "X=F();",
        "Функция F() Возврат 1; КонецФункции",
        "X=F();",
    )


def test_adjacent_assignments_have_touching_extents():
    parsed = parse_cell(_original("А=1;Б=2;"), PythonParserTarget.from_generated())
    assert tuple(p.extent for p in parsed.items) == (SourceSpan(0, 4), SourceSpan(4, 8))


@pytest.mark.parametrize("source", ["", " \n", "// comment", ";;;"])
def test_empty_parts(source):
    parsed = parse_cell(_original(source),PythonParserTarget.from_generated())
    assert parsed.items==()


def test_long_parts_and_method_tail():
    source="X=1;"*2000+"F(,X);"
    parsed=parse_cell(_original(source),PythonParserTarget.from_generated())
    assert len(parsed.items)==2001
    assert parsed.source.text[parsed.items[-1].extent.start:parsed.items[-1].extent.end]=="F(,X);"
    body="Процедура P() "+source+" КонецПроцедуры"
    method=parse_cell(_original(body),PythonParserTarget.from_generated()).items[0]
    statements = method.node.Declaration.Body.Code.Items
    assert len(statements) == 2001
    last = statements[-1].span
    assert body[last.start:last.end] == "F(,X)"


@pytest.mark.parametrize(
    ("prefix", "continuation"),
    [
        ("(А,) // хвост\r\n ", ".M(B).E+С"),
        ("(А,Б) ", "[I()].E+С"),
        ("(А,Б) ", "+ С*Д"),
        ("(,)", ".Поле"),
        ("(,А)", ".B"),
        ("(Ф(А,Б),,В) ", "И Г"),
        ("(Ф(А,Б))", ".Поле"),
        ("(А)", "[0]"),
        ("()", ".Поле"),
        (" () ", "+ А"),
        ("() ", ">= Б"),
        ("() // хвост\r\n", "ИЛИ А"),
    ],
)
@pytest.mark.parametrize(
    ("entrypoint", "before", "after"),
    [
        ("ОтдельнаяИнструкция", "", ""),
        ("ЯчейкаНоутбука", "", ";"),
        ("Модуль", "Процедура P() ", "; КонецПроцедуры"),
    ],
)
def test_raise_rejects_invalid_continuation_after_parentheses(
    prefix, continuation, entrypoint, before, after
):
    statement = before + "ВызватьИсключение" + prefix
    source = statement + continuation + after

    with pytest.raises(BslParseError) as error:
        PythonParserTarget.from_generated().parse_tokens_ast(tokenize(source), entrypoint)

    assert error.value.code == "unexpected_token"
    assert error.value.span == SourceSpan(len(statement), len(statement))


def test_raise_distinguishes_empty_parentheses_from_omitted_argument_slots():
    parser = PythonParserTarget.from_generated()
    empty = parser.parse_tokens_ast(tokenize("Raise()"), "ОтдельнаяИнструкция").Parameters
    assert empty.First is None and empty.Rest == () and empty.Tail is None

    params = parser.parse_tokens_ast(
        tokenize("Raise(,A,,B,)"), "ОтдельнаяИнструкция"
    ).Parameters
    assert params.First is None
    a, middle, b, last = params.Rest
    assert (a.Root.Name, b.Root.Name) == ("A", "B")
    assert middle.span == SourceSpan(9, 9)
    assert last.span == SourceSpan(12, 12)
