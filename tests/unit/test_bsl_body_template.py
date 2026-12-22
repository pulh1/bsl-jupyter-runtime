import pytest

from onec_runtime.bsl.compilation.cell.compiled_cell import (
    CallPlaceholder,
    CompilationDiagnostic,
    FreeRootPlaceholder,
)
from onec_runtime.bsl.compilation.cell.emission import emit_body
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
from onec_runtime.bsl.source.coordinates import SourceSpan
from onec_runtime.bsl.source.mapping import (
    Copy,
    CopyHit,
    SourceTransformBuilder,
    SyntheticHit,
    candidate_chain,
)


def body(text):
    original = OriginalSource(
        SourceRef(SourceUnitKind.NOTEBOOK_CELL, "test", 1, source_sha256(text)), text
    )
    parsed = parse_cell(original, PythonParserTarget.from_generated())
    analysis = analyze_cell(parsed)
    assert not isinstance(analysis, CompilationDiagnostic), analysis.code
    return emit_body(parsed, analysis)


def test_adjacent_calls_are_one_continuous_copy():
    source = "F();G();"
    template = body(source).template
    full = SourceSpan(0, len(source))
    assert template.text == source
    assert template.source_map.segments == (Copy(full, full),)


@pytest.mark.parametrize(
    "gap", ["", " // комментарий\n", " // комментарий\r\n", " // комментарий\r"]
)
def test_body_preserves_gap_between_assignments(gap):
    template = body(f"А=1;{gap}Б=2;").template
    first = '__Jupyter1C_Переменные.Вставить("А",1);'
    second = '__Jupyter1C_Переменные.Вставить("Б",2);'
    assert template.text == first + gap + second

    # Include the semicolon so even adjacent statements have a nonempty query.
    generated = SourceSpan(len(first) - 1, len(first) + len(gap))
    original = SourceSpan(3, 4 + len(gap))
    assert template.source_map.project(generated).hits == (
        CopyHit(generated, original),
    )


def test_template_slots_are_original_template_ranges():
    result = body("Итог=Расчеты.Скидка(Сумма);")
    assert (
        result.template.text
        == '__Jupyter1C_Переменные.Вставить("Итог",Расчеты.Скидка(Сумма));'
    )
    assert result.placeholders == (
        CallPlaceholder(("Расчеты", "Скидка"), SourceSpan(39, 53)),
        FreeRootPlaceholder("Сумма", SourceSpan(54, 59)),
    )
    name = SourceSpan(47, 53)
    assert result.template.source_map.project(name).hits == (
        CopyHit(name, SourceSpan(13, 19)),
    )
    for src, expected in [
        ("F(G(А),А);", [("F",), ("G",), "А", "А"]),
        (
            "Справочники.Номенклатура.СоздатьЭлемент();",
            [("Справочники", "Номенклатура", "СоздатьЭлемент")],
        ),
        (
            "Модуль.Обновить(R[I()], G(,А));",
            [("Модуль", "Обновить"), "R", ("I",), ("G",), "А"],
        ),
        ("R[I()].М();", ["R", ("I",)]),
    ]:
        result = body(src)
        values = [
            p.path if isinstance(p, CallPlaceholder) else p.name
            for p in result.placeholders
        ]
        assert values == expected
        assert result.template.text == src


@pytest.mark.parametrize("path", [(), ["R", "F"], ("",), ("R", None, "F")])
def test_call_path_requires_an_immutable_sequence_of_nonempty_names(path):
    with pytest.raises(ValueError):
        CallPlaceholder(path, SourceSpan(0, 3))


def test_emission_uses_complete_call_path_and_skips_names_in_comments_and_strings():
    source = 'R // S\r\n . B.F("R.B", AA);'
    result = body(source)
    assert result.template.text == source
    assert result.placeholders == (
        CallPlaceholder(("R", "B", "F"), SourceSpan(0, 14)),
        FreeRootPlaceholder("AA", SourceSpan(22, 24)),
    )


def test_assignment_prefix_uses_the_operator_between_target_and_expression():
    template = body("X // =\r\n = F(A = B);")
    assert template.template.text == '__Jupyter1C_Переменные.Вставить("X", F(A = B));'


def test_lexical_receiver_never_becomes_call_placeholder():
    free = body("Y = R.Метод();")
    assert [p.path for p in free.placeholders] == [("R", "Метод")]
    lexical = body("Y = R.Метод(); R = 1;")
    assert "__Jupyter1C_Переменные.R.Метод()" in lexical.template.text
    assert lexical.placeholders == ()
    for statement in ("ДобавитьОбработчик", "УдалитьОбработчик"):
        free = body(f"{statement} Источник.Событие, R.Принять;")
        assert free.placeholders[-1].path == ("R", "Принять")
        lexical = body(f"{statement} Источник.Событие, R.Принять; R=1;")
        assert "__Jupyter1C_Переменные.R.Принять;" in lexical.template.text
        assert (
            len(lexical.placeholders) == 1
            and lexical.placeholders[0].name == "Источник"
        )


def test_handler_placeholders_without_parentheses():
    result = body("Принять=1; ДобавитьОбработчик Источник.Событие, Принять;")
    assert result.placeholders[-1].path == ("Принять",)
    assert result.template.text.endswith("Принять;")


def test_frame_and_messages_and_no_body():
    result = body("А=КонтекстОтладки.Сумма;")
    assert result.requires_debug_context and not result.potential_direct_write_roots
    assert result.placeholders == ()
    assert body("Процедура P() КонецПроцедуры") is None
    result = body("Message(F(),G());")
    assert "__Jupyter1C_Сообщить(F(),G())" in result.template.text
    assert [p.path for p in result.placeholders] == [("F",), ("G",)]


def test_raise_grouped_frame_keeps_arguments_indices_and_tail_once():
    source = "ВызватьИсключение ((КонтекстОтладки.X[I()].M(F(A)))) + G(B);"
    template = body(source)
    assert template.requires_debug_context
    assert template.potential_direct_write_roots == ()
    assert template.template.text == (
        "ВызватьИсключение ((__Jupyter1C_КонтекстОтладки.X[I()].M(F(A)))) + G(B);"
    )
    assert [
        p.path if isinstance(p, CallPlaceholder) else p.name
        for p in template.placeholders
    ] == [("I",), ("F",), "A", ("G",), "B"]
    frame = SourceSpan(20, 20 + len("__Jupyter1C_КонтекстОтладки"))
    expected = SyntheticHit(frame, SourceSpan(20, 35))
    mapping = template.template.source_map
    assert mapping.project(frame).hits == (expected,)
    assert mapping.candidates(SourceSpan(20, 35)) == (expected,)
    field = SourceSpan(frame.end + 1, frame.end + 2)
    assert mapping.project(field).hits == (CopyHit(field, SourceSpan(36, 37)),)


def test_loop_form_and_nested_controls_are_accepted_offline():
    for source in (
        "Для I=1 По 2 Цикл F(I); КонецЦикла; X=I;",
        "Для Каждого X Из R Цикл Продолжить; КонецЦикла;",
        "Для I=1 По 2 Цикл КонецЦикла;",
        "Для I=1 По 2 Цикл Для J=1 По 2 Цикл Прервать; КонецЦикла; Продолжить; КонецЦикла;",
    ):
        result = body(source)
        keyword = SourceSpan(0, len("Для"))
        assert result.template.text.startswith("Для ")
        assert result.template.source_map.project(keyword).hits == (
            CopyHit(keyword, keyword),
        )
        assert "Вставить(" in result.template.text
        PythonParserTarget.from_generated().parse_tokens_ast(
            tokenize(result.template.text), "ЯчейкаНоутбука"
        )


def test_messages_preserve_omitted_and_nested_actuals():
    result = body("Сообщить(, F()); R.Message(G());")
    assert "__Jupyter1C_Сообщить(, F())" in result.template.text
    assert "R.Message(G())" in result.template.text
    assert [p.path for p in result.placeholders] == [("F",), ("R", "Message"), ("G",)]


def test_message_designator_and_member_are_not_intercepted():
    template = body(
        "Message=1; ДобавитьОбработчик X.E, Message; mEsSaGe(,F()); R.Сообщить(G());"
    )
    assert template.template.text == (
        '__Jupyter1C_Переменные.Вставить("Message",1); ДобавитьОбработчик X.E, Message; '
        "__Jupyter1C_Сообщить(,F()); R.Сообщить(G());"
    )
    assert [
        p.path if isinstance(p, CallPlaceholder) else p.name
        for p in template.placeholders
    ] == ["X", ("Message",), ("F",), ("R", "Сообщить"), ("G",)]


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("ПолучитьОбъект().Свойство", [("ПолучитьОбъект",)]),
        ("ПолучитьМассив()[0]", [("ПолучитьМассив",)]),
        ("Объект.Метод().Поле", [("Объект", "Метод")]),
        ("A[0].B()", ["A"]),
    ],
)
def test_call_in_value_can_precede_or_follow_an_index_or_field(expression, expected):
    template = body("X=" + expression + ";")
    assert template.template.text == f'__Jupyter1C_Переменные.Вставить("X",{expression});'
    assert [
        p.path if isinstance(p, CallPlaceholder) else p.name
        for p in template.placeholders
    ] == expected


def test_optional_final_semicolons_do_not_merge_loop_sync_with_statement():
    for statement in ("F(I)", "X=I", "Прервать", "Если Флаг Тогда F(I); КонецЕсли"):
        for header in ("Для I=1 По 2 Цикл", "Для Каждого I Из R Цикл"):
            result = body(header + " " + statement + " // comment\r\nКонецЦикла;")
            PythonParserTarget.from_generated().parse_tokens_ast(
                tokenize(result.template.text), "ЯчейкаНоутбука"
            )


def test_compact_loop_assignment_closes_before_sync():
    for header in ("Для I=1 По 2 Цикл", "Для Каждого I Из R Цикл"):
        source = header + " X=F()КонецЦикла;"
        result = body(source)
        PythonParserTarget.from_generated().parse_tokens_ast(
            tokenize(result.template.text), "ЯчейкаНоутбука"
        )
        assert result.template.text.count("F()") == 1
        start = result.template.text.index("F()")
        origin = source.index("F()")
        for offset in range(3):
            query = SourceSpan(start + offset, start + offset + 1)
            assert result.template.source_map.project(query).hits == (
                CopyHit(query, query.shift(origin - start)),
            )


@pytest.mark.parametrize("header", ["Для I=1 По 2 Цикл", "Для Каждого I Из R Цикл"])
def test_nested_loop_closes_compact_assignment_before_inner_sync(header):
    source = "Для J=1 По 2 Цикл " + header + " X=F()КонецЦикла КонецЦикла;"
    body_template = body(source)
    artifact = body_template.template
    PythonParserTarget.from_generated().parse_tokens_ast(
        tokenize(artifact.text), "ЯчейкаНоутбука"
    )
    assert (
        'Вставить("X",F());\n__Jupyter1C_Счетчик18=__Jupyter1C_Переменные.I;'
        in artifact.text
    )
    assert body_template.placeholders[-1].path == ("F",)
    end = artifact.text.index("F()") + len("F()")
    close = SourceSpan(end, end + 1)
    target = SourceSpan(source.index("X"), source.index("X") + 1)
    assert artifact.source_map.project(close).hits == (SyntheticHit(close, target),)
    sync = SourceSpan(end + 1, end + 2)
    counter = SourceSpan(source.index("I"), source.index("I") + 1)
    assert artifact.source_map.project(sync).hits == (SyntheticHit(sync, counter),)


def _test_materialize(template, fields, modules, *, methods=None):
    """Test-only consumer: no source parsing or inspection outside slot spans."""
    methods = methods or {}
    out = SourceTransformBuilder(template.template.text)
    cursor = 0
    for slot in template.placeholders:
        span = slot.template_span
        out.copy(SourceSpan(cursor, span.start))
        if isinstance(slot, CallPlaceholder):
            root = slot.path[0]
            root_span = SourceSpan(span.start, span.start + len(root))
            if len(slot.path) > 1 and root.casefold() in fields:
                out.synthetic("__Jupyter1C_Переменные.", root_span)
                out.copy(span)
            elif len(slot.path) > 1 and root.casefold() in modules:
                out.synthetic(modules[root.casefold()], root_span)
                out.copy(SourceSpan(root_span.end, span.end))
            elif len(slot.path) == 1 and root.casefold() in methods:
                out.synthetic(methods[root.casefold()] + ".", root_span)
                out.copy(span)
            else:
                out.copy(span)
        else:
            if slot.name.casefold() in fields:
                out.synthetic("__Jupyter1C_Переменные.", span)
            out.copy(span)
        cursor = span.end
    out.copy(SourceSpan(cursor, len(template.template.text)))
    return out.finish()


def test_template_binding_uses_slots_only_and_preserves_suffix_trivia():
    result = body("Y=R // comment\n.Метод(А);")
    fields = {"r": None}  # Existing field with the value Неопределено.
    field = _test_materialize(result, fields, {"r": "PinnedR"})
    pinned = _test_materialize(result, {}, {"r": "PinnedR"})
    native = _test_materialize(result, {}, {})
    assert "__Jupyter1C_Переменные.R // comment\n.Метод(А)" in field.text
    assert "PinnedR // comment\n.Метод(А)" in pinned.text
    assert "R // comment\n.Метод(А)" in native.text
    for artifact in (field, pinned, native):
        assert artifact.text.count("Метод(А)") == 1
        PythonParserTarget.from_generated().parse_tokens_ast(
            tokenize(artifact.text), "ЯчейкаНоутбука"
        )
    root = SourceSpan(2, 3)
    name = SourceSpan(16, 21)
    for artifact, receiver in ((field, "__Jupyter1C_Переменные."), (pinned, "PinnedR")):
        chain = (artifact.source_map, result.template.source_map)
        i = artifact.text.rindex(receiver)
        generated = SourceSpan(i, i + len(receiver))
        expected = SyntheticHit(generated, root)
        assert artifact.source_map.project(generated).project(
            result.template.source_map
        ).hits == (expected,)
        assert expected in candidate_chain(chain, root)
        i = artifact.text.index("Метод")
        expected = CopyHit(SourceSpan(i, i + 5), name)
        assert artifact.source_map.project(expected.generated).project(
            result.template.source_map
        ).hits == (expected,)
        assert candidate_chain(chain, name) == (expected,)
    free = body("P(А);")
    declared = body("P(А); А=1;")
    assert _test_materialize(free, {}, {}).text == "P(А);"
    assert _test_materialize(declared, {}, {}).text.startswith(
        "P(__Jupyter1C_Переменные.А);"
    )
    for code in (
        "Y=R.Метод(); R=1;",
        "ДобавитьОбработчик Источник.Событие, R.Принять; R=1;",
    ):
        result = body(code)
        assert "PinnedR" not in _test_materialize(result, {}, {"r": "PinnedR"}).text


def test_handler_head_and_nested_reads_have_separate_placeholders():
    source = "ДобавитьОбработчик F(R.A).Evt, H.G(T.B[I(U.C)]);"
    result = body(source)
    assert [
        p.path if isinstance(p, CallPlaceholder) else p.name for p in result.placeholders
    ] == [("F",), "R", ("H", "G"), "T", ("I",), "U"]
    span = result.placeholders[2].template_span
    assert result.template.text[span.start : span.end] == "H.G"


def test_bare_handler_uses_pinned_method_even_with_same_named_field():
    for operator in ("ДобавитьОбработчик", "УдалитьОбработчик"):
        source = f"{operator} Источник.Событие, Принять;"
        result = body(source)
        artifact = _test_materialize(
            result, {"принять": None}, {}, methods={"принять": "Pinned"}
        )
        assert artifact.text.endswith("Pinned.Принять;")
        tree = PythonParserTarget.from_generated().parse_tokens_ast(
            tokenize(artifact.text), "ЯчейкаНоутбука"
        )
        handler = tree.Elements.Items[0].Handler
        assert handler.Root.Name == "Pinned"
        assert handler.Postfix[0].Member.Name == "Принять"
        origin = SourceSpan(source.index("Принять"), source.index("Принять") + 7)
        start = artifact.text.index("Pinned.")
        chain = (artifact.source_map, result.template.source_map)
        prefix = SyntheticHit(SourceSpan(start, start + 7), origin)
        name = CopyHit(SourceSpan(start + 7, start + 14), origin)
        handler = artifact.source_map.project(SourceSpan(start, start + 14))
        assert handler.project(result.template.source_map).hits == (prefix, name)
        assert candidate_chain(chain, origin) == (prefix, name)


def test_same_line_argument_occurrences_keep_distinct_original_positions():
    source = "Если Флаг Тогда Заполнить(А); Иначе Заполнить(А); КонецЕсли;"
    result = body(source)
    bound = _test_materialize(result, {}, {})
    slots = [
        p
        for p in result.placeholders
        if isinstance(p, FreeRootPlaceholder) and p.name == "А"
    ]
    assert len(slots) == 2
    for slot, expected in zip(
        slots, (SourceSpan(26, 27), SourceSpan(46, 47)), strict=True
    ):
        projection = bound.source_map.project(slot.template_span).project(
            result.template.source_map
        )
        assert projection.hits == (CopyHit(slot.template_span, expected),)
