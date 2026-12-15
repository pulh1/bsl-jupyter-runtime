import pytest

from onec_runtime.bsl.compilation.cell.compiled_cell import CompilationDiagnostic
from onec_runtime.bsl.compilation.cell.semantics import (
    AccessRole,
    AccessRootKind,
    analyze_cell,
)
from onec_runtime.bsl.compilation.cell.syntax import parse_cell
from onec_runtime.bsl.language.parser_target import PythonParserTarget
from onec_runtime.bsl.source.artifacts import (
    OriginalSource,
    SourceRef,
    SourceUnitKind,
    source_sha256,
)
from onec_runtime.bsl.source.coordinates import SourceSpan


def analyze(text):
    original = OriginalSource(
        SourceRef(SourceUnitKind.NOTEBOOK_CELL, "test", 1, source_sha256(text)), text
    )
    parsed = parse_cell(original, PythonParserTarget.from_generated())
    return parsed, analyze_cell(parsed)


def test_notebook_scope_covers_earlier_reads_but_not_method_calls():
    _, analysis = analyze(
        "F=1; Y=R.Метод(); R=1; X=F(); Функция f() Возврат 1; КонецФункции"
    )
    assert not isinstance(analysis, CompilationDiagnostic)
    assert {
        (use.access.root_name, use.root_kind, use.role)
        for uses in analysis.accesses
        for use in uses
    } == {
        ("F", AccessRootKind.NOTEBOOK, AccessRole.TARGET),
        ("Y", AccessRootKind.NOTEBOOK, AccessRole.TARGET),
        ("R", AccessRootKind.NOTEBOOK, AccessRole.VALUE),
        ("R", AccessRootKind.NOTEBOOK, AccessRole.TARGET),
        ("X", AccessRootKind.NOTEBOOK, AccessRole.TARGET),
        ("F", AccessRootKind.METHOD_NAME, AccessRole.VALUE),
    }
    assert analysis.accesses[1][1].call_head.path == ("R", "Метод")


def test_method_resolves_parameters_and_explicit_and_implicit_locals():
    _, analysis = analyze("Функция f(Знач A) Перем B; C=1; Возврат A+B+C; КонецФункции")
    assert {
        (use.access.root_name, use.root_kind)
        for use in analysis.accesses[0]
        if use.role is AccessRole.VALUE
    } == {
        ("A", AccessRootKind.LOCAL),
        ("B", AccessRootKind.LOCAL),
        ("C", AccessRootKind.LOCAL),
    }


def test_late_bindings_span_the_cell_body_but_stay_local_to_each_method():
    _, analysis = analyze(
        "Y=R; "
        "Процедура P() F(R); r=1; КонецПроцедуры "
        "Процедура Q() F(R); КонецПроцедуры "
        "r=2;"
    )
    assert [
        use.root_kind
        for part in analysis.accesses
        for use in part
        if use.access.root_name == "R"
    ] == [AccessRootKind.NOTEBOOK, AccessRootKind.LOCAL, AccessRootKind.FREE]


def test_earlier_access_error_wins_over_later_declaration_errors():
    _, error = analyze(
        "X=КонтекстОтладки; Процедура F() КонецПроцедуры "
        "Процедура f() КонецПроцедуры __Jupyter1C_x=1;"
    )
    assert error.code == "capture_root_shape"
    assert error.span == SourceSpan(2, 17)


def test_member_and_index_writes_do_not_declare_notebook_variables():
    _, analysis = analyze("A.B=1; A[I]=V; Символы=1; Message=2;")
    assert [
        (use.access.root_name, use.root_kind)
        for uses in analysis.accesses
        for use in uses
        if use.role is AccessRole.TARGET
    ] == [
        ("A", AccessRootKind.FREE),
        ("A", AccessRootKind.FREE),
        ("Символы", AccessRootKind.NOTEBOOK),
        ("Message", AccessRootKind.NOTEBOOK),
    ]


def test_index_write_after_call_does_not_declare_its_callee():
    parsed, analysis = analyze("R()[I()]=V(); X=R;")
    (target, index, value), (_, read) = analysis.accesses
    assert [use.access.root_name for use in (target, index, value)] == ["R", "I", "V"]
    assert (target.role, target.root_kind) == (AccessRole.TARGET, AccessRootKind.METHOD_NAME)
    assert target.access.assignment is parsed.items[0].node
    assert target.access.direct_assignment is None
    assert target.access.has_index
    assert target.access.root_span == SourceSpan(0, 1)
    assert read.root_kind is AccessRootKind.FREE


def test_handler_postfix_and_nested_reads_keep_separate_roles():
    _, analysis = analyze("ДобавитьОбработчик F(R.A).Evt, (H).G(T.B[I(U.C)]);")
    assert [
        (use.access.root_name, use.role, use.access.has_index)
        for use in analysis.accesses[0]
    ] == [
        ("F", AccessRole.EVENT, False),
        ("R", AccessRole.VALUE, False),
        ("H", AccessRole.HANDLER, False),
        ("T", AccessRole.VALUE, True),
        ("I", AccessRole.VALUE, False),
        ("U", AccessRole.VALUE, False),
    ]


def test_frame_roles_and_candidates():
    _, analysis = analyze(
        "А=КонтекстОтладки.Сумма; Если Флаг Тогда КонтекстОтладки.Б=10; КонецЕсли; КонтекстОтладки.б=2; ВызватьИсключение; КонтекстОтладки.А=1;"
    )
    assert analysis.requires_debug_context is True
    assert analysis.potential_direct_write_roots == ("Б", "А")
    _, reading = analyze("F(КонтекстОтладки.M); КонтекстОтладки.M[0]=2;")
    assert reading.requires_debug_context and reading.potential_direct_write_roots == ()
    _, local = analyze(
        "Функция F(КонтекстОтладки) Возврат КонтекстОтладки.X; КонецФункции"
    )
    assert not isinstance(local, CompilationDiagnostic)
    assert not local.requires_debug_context


@pytest.mark.parametrize(
    "text",
    [
        "КонтекстОтладки=1;",
        "X=КонтекстОтладки;",
        'X=КонтекстОтладки["X"];',
        "Функция F() Возврат КонтекстОтладки.X; КонецФункции",
        "X=e1cRuntimeКонтекст.КонтекстОтладки.X;",
        'X=e1cRuntimeКонтекст["КонтекстОтладки"].X;',
        'e1cRuntimeКонтекст.Свойство("КонтекстОтладки", X);',
        "Выполнить(Код);",
        "ВызватьИсключение(,А).B;",
    ],
)
def test_invalid_static_forms(text):
    _, result = analyze(text)
    assert isinstance(result, CompilationDiagnostic)


@pytest.mark.parametrize(
    ("source", "statement"),
    [
        ("Выполнить Код;", "Выполнить Код"),
        ("Execute Code;", "Execute Code"),
        ("Execute(Code);", "Execute(Code)"),
        ("Пока Флаг Цикл Выполнить(Код); КонецЦикла;", "Выполнить(Код)"),
        (
            "Если Флаг Тогда Попытка Execute(Code) Исключение F(); "
            "КонецПопытки; КонецЕсли;",
            "Execute(Code)",
        ),
    ],
)
def test_dynamic_execute_is_forbidden_throughout_cell_body(source, statement):
    _, error = analyze(source)
    start = source.index(statement)
    assert error.code == "dynamic_execute"
    assert error.span == SourceSpan(start, start + len(statement))


def test_method_execute_operand_still_checks_free_debug_context():
    source = "Процедура P() Выполнить(КонтекстОтладки.Код); КонецПроцедуры"
    _, error = analyze(source)
    assert error.code == "worker_free_debug_context"
    assert error.span == SourceSpan(source.index("КонтекстОтладки"), source.index("."))


@pytest.mark.parametrize("in_method", [False, True])
@pytest.mark.parametrize(
    ("arguments", "offending"),
    [
        ("(А,) // хвост\r\n .M(B).E+С", ".M(B)"),
        ("(А,Б) [I()].E+С", "[I()]"),
        ("(А,Б) + С*Д", "+ С*Д"),
        ("(,).Поле", ".Поле"),
        ("(А,Б)", None),
        ("(А).Поле", None),
        ("(А)[0]", None),
        ("(А) + Б", None),
        ("().Поле", None),
    ],
)
def test_raise_continuation_uses_original_marker_in_both_scopes(
    arguments, offending, in_method
):
    source = f"ВызватьИсключение{arguments};"
    if in_method:
        source = f"Процедура P() {source} КонецПроцедуры"
    _, result = analyze(source)
    if offending is None:
        assert not isinstance(result, CompilationDiagnostic)
    else:
        start = source.index(offending)
        assert result.code == "raise_continuation"
        assert result.span == SourceSpan(start, start + len(offending))


def test_duplicate_and_reserved_identifiers():
    _, error = analyze(
        "Процедура F()\nКонецПроцедуры\nФункция f()\nВозврат 1;\nКонецФункции"
    )
    assert error.code == "duplicate_method"
    assert error.span == SourceSpan(37, 38)
    assert error.related_spans == (SourceSpan(10, 11),)
    _, error = analyze("Объект.__jUpYtEr1C_X();")
    assert error.code == "reserved_identifier" and error.span == SourceSpan(7, 20)
    _, error = analyze("X=1; Функция mEsSaGe() Возврат 1; КонецФункции")
    assert error.code == "reserved_message_method"
    _, success = analyze('Объект["__Jupyter1C_X"]=1; X__Jupyter1C_Y=2; __Jupyter1CX=3;')
    assert not isinstance(success, CompilationDiagnostic)


@pytest.mark.parametrize("statement", ["ДобавитьОбработчик", "УдалитьОбработчик"])
def test_handler_name_resolves_to_method_despite_notebook_variable(statement):
    source = (
        f"Принять=1; {statement} Источник.Событие, Принять; "
        "Процедура Принять() КонецПроцедуры"
    )
    _, analysis = analyze(source)
    assert {
        (source[use.access.root_span.start : use.access.root_span.end], use.root_kind, use.role)
        for use in analysis.accesses[1]
    } == {
        ("Источник", AccessRootKind.FREE, AccessRole.EVENT),
        ("Принять", AccessRootKind.METHOD_NAME, AccessRole.HANDLER),
    }
    event, handler = analysis.accesses[1]
    assert event.call_head is None
    assert handler.call_head.path == ("Принять",)
    assert handler.call_head.span == handler.access.root_span


@pytest.mark.parametrize(
    ("source", "scope"),
    [
        ("X=((R).First)[I()].Last;", AccessRootKind.FREE),
        (
            "Процедура P(R) X=((R).First)[I()].Last; КонецПроцедуры",
            AccessRootKind.LOCAL,
        ),
        ("X=((R).First)[I()].Last; R=1;", AccessRootKind.NOTEBOOK),
    ],
)
def test_grouped_access_keeps_members_with_lexically_resolved_root(source, scope):
    _, analysis = analyze(source)
    uses = analysis.accesses[0]
    (root,) = (use for use in uses if use.access.root_name == "R")
    assert (root.root_kind, root.role) == (scope, AccessRole.VALUE)
    assert source[root.access.root_span.start : root.access.root_span.end] == "R"
    assert root.access.postfix == ()
    assert not root.access.has_index
    assert root.call_head is None
    assert [source[p.span.start : p.span.end] for p in root.outer_postfix] == [
        ".First",
        "[I()]",
        ".Last",
    ]
    (index,) = (use for use in uses if use.access.root_name == "I")
    assert (index.root_kind, index.role) == (
        AccessRootKind.METHOD_NAME,
        AccessRole.VALUE,
    )
    assert index.outer_postfix == ()
    assert source[index.access.root_span.start : index.access.root_span.end] == "I"


def test_grouped_local_value_does_not_require_debug_context():
    _, analysis = analyze(
        "Функция F(КонтекстОтладки) Возврат ((КонтекстОтладки)).X; КонецФункции"
    )
    assert not isinstance(analysis, CompilationDiagnostic)
    assert not analysis.requires_debug_context


def test_frame_literal_grouping_and_omitted_output():
    for source in (
        'X=e1cRuntimeКонтекст[("КонтекстОтладки")].X;',
        'e1cRuntimeКонтекст.Свойство(("КонтекстОтладки"), X);',
    ):
        _, result = analyze(source)
        assert isinstance(result, CompilationDiagnostic)
        assert result.code == "protected_debug_context"
    for source in (
        'X=e1cRuntimeКонтекст.Свойство("КонтекстОтладки");',
        'X=e1cRuntimeКонтекст.Свойство("КонтекстОтладки",);',
    ):
        _, result = analyze(source)
        assert not isinstance(result, CompilationDiagnostic)


@pytest.mark.parametrize("receiver", ["e1cRuntimeКонтекст", "(e1cRuntimeКонтекст)"])
def test_protected_member_diagnostic_includes_dot_after_comment(receiver):
    source = f"Х={receiver} // комментарий\r\n . КонтекстОтладки.X;"
    _, error = analyze(source)
    assert error.code == "protected_debug_context"
    assert error.span == SourceSpan(source.index("."), source.index(".X"))


@pytest.mark.parametrize(
    ("postfix", "span"),
    [
        (".КонтекстОтладки.X", SourceSpan(38, 54)),
        ('["КонтекстОтладки"].X', SourceSpan(38, 57)),
        ('.Свойство("КонтекстОтладки", X)', SourceSpan(38, 69)),
    ],
)
def test_raise_continuation_checks_protected_receiver(postfix, span):
    _, error = analyze(f"ВызватьИсключение (e1cRuntimeКонтекст){postfix};")
    assert isinstance(error, CompilationDiagnostic)
    assert error.code == "protected_debug_context"
    assert error.span == span


@pytest.mark.parametrize(
    ("first", "second", "expression", "code", "span", "related"),
    [
        (
            "КонтекстОтладки",
            "",
            "КонтекстОтладки.X",
            "duplicate_method",
            SourceSpan(75, 76),
            (SourceSpan(10, 11),),
        ),
        (
            "",
            "КонтекстОтладки",
            "КонтекстОтладки.X",
            "worker_free_debug_context",
            SourceSpan(16, 31),
            (),
        ),
        (
            "e1cRuntimeКонтекст",
            "",
            "e1cRuntimeКонтекст.КонтекстОтладки.X",
            "duplicate_method",
            SourceSpan(97, 98),
            (SourceSpan(10, 11),),
        ),
        (
            "",
            "e1cRuntimeКонтекст",
            "e1cRuntimeКонтекст.КонтекстОтладки.X",
            "protected_debug_context",
            SourceSpan(34, 50),
            (),
        ),
    ],
)
def test_duplicate_method_never_changes_scope_of_first_declaration(
    first, second, expression, code, span, related
):
    _, error = analyze(
        f"Процедура F({first}) X={expression}; КонецПроцедуры "
        f"Процедура f({second}) КонецПроцедуры"
    )
    assert isinstance(error, CompilationDiagnostic)
    assert (error.code, error.span, error.related_spans) == (code, span, related)


@pytest.mark.parametrize(
    ("expression", "path", "spelling"),
    [
        ("Рассчитать()", ("Рассчитать",), "Рассчитать"),
        (
            "РасчетЗарплаты.Рассчитать()",
            ("РасчетЗарплаты", "Рассчитать"),
            "РасчетЗарплаты.Рассчитать",
        ),
        ("A.B.C()", ("A", "B", "C"), "A.B.C"),
        ("A.B().C()", ("A", "B"), "A.B"),
        ("A[0].B()", None, None),
        ("A.B", None, None),
        ("(A).B()", None, None),
        ("(A.B()).C()", ("A", "B"), "A.B"),
        ("A //a\r. A //b\n (A)", ("A", "A"), "A //a\r. A"),
    ],
)
def test_call_head_stops_at_first_operation_in_author_coordinates(
    expression, path, spelling
):
    source = "X=" + expression + ";"
    _, analysis = analyze(source)
    use = analysis.accesses[0][1]
    head = use.call_head
    if path is None:
        assert head is None
    else:
        assert head.path == path
        assert head.qualified is (len(path) > 1)
        assert source[head.span.start : head.span.end] == spelling
        assert head.span.start == use.access.root_span.start


def test_direct_assignment_belongs_to_target_and_keeps_empty_ordinals():
    source = "X=F(X); Процедура P() КонецПроцедуры X.Поле=Y; X[I()]=G();"
    parsed, analysis = analyze(source)
    assert isinstance(analysis.accesses, tuple)
    first, empty, member, indexed = analysis.accesses
    assert empty == ()
    target, call, actual = first
    assert target.access.direct_assignment is parsed.items[0].node
    assert target.access.direct_assignment.Head.Head is target.access.root
    assert all(
        use.access.direct_assignment is None for use in (call, actual, *member, *indexed)
    )


def test_statement_steps_keep_only_root_and_nested_reads_in_lexical_order():
    text = "R.Первый(A())[I()].Второй(B()).Поле = V(); R[0].Метод();"
    _, analysis = analyze(text)
    target, actual, index, other, rhs = analysis.accesses[0]
    assert target.role is AccessRole.TARGET
    assert target.call_head.path == ("R", "Первый")
    assert target.access.span == SourceSpan(0, text.index(" ="))
    assert [u.access.root_name for u in (actual, index, other, rhs)] == ["A", "I", "B", "V"]
    assert all(u.role is AccessRole.VALUE for u in (actual, index, other, rhs))
    (call,) = analysis.accesses[1]
    assert call.role is AccessRole.STATEMENT and call.call_head is None
    assert call.access.has_index


def test_long_statement_chain_is_resolved_iteratively():
    source = "R" + ".Поле" * 2_000 + ".Метод();"
    _, analysis = analyze(source)
    (use,) = analysis.accesses[0]
    assert use.role is AccessRole.STATEMENT
    assert use.call_head.path == ("R",) + ("Поле",) * 2_000 + ("Метод",)
    assert use.call_head.span == SourceSpan(0, source.index("("))
