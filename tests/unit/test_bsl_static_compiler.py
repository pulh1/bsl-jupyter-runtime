from __future__ import annotations

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest

from onec_runtime.bsl.compilation.cell.compiled_cell import (
    CallPlaceholder,
    CompilationDiagnostic,
    CompiledCell,
)
from onec_runtime.bsl.compilation.cell.compiler import BslCompiler
from onec_runtime.bsl.source.artifacts import SourceRef, SourceUnitKind, source_sha256
from onec_runtime.bsl.source.coordinates import Boundary, SourceSpan
from onec_runtime.bsl.source.mapping import (
    CopyHit,
    SourceTransformBuilder,
    SyntheticHit,
    candidate_chain,
)


def ref(text, unit="book/cell", revision=0):
    return SourceRef(SourceUnitKind.NOTEBOOK_CELL, unit, revision, source_sha256(text))


@pytest.mark.parametrize("statement", ["ДобавитьОбработчик", "УдалитьОбработчик"])
@pytest.mark.parametrize(
    ("handler", "code", "offending"),
    [
        ("КонтекстОтладки.Принять", "capture_root_shape", "КонтекстОтладки"),
        (
            "e1cRuntimeКонтекст.КонтекстОтладки.Принять",
            "protected_debug_context",
            ".КонтекстОтладки",
        ),
        (
            'e1cRuntimeКонтекст["КонтекстОтладки"]',
            "protected_debug_context",
            '["КонтекстОтладки"]',
        ),
        (
            'e1cRuntimeКонтекст.Свойство("КонтекстОтладки", X)',
            "protected_debug_context",
            '.Свойство("КонтекстОтладки", X)',
        ),
    ],
)
def test_handler_receiver_enforces_frame_access_rules(statement, handler, code, offending):
    text = f"{statement} X.E, {handler};"
    error = BslCompiler().compile(text, ref(text))
    assert isinstance(error, CompilationDiagnostic)
    assert error.code == code
    start = text.index(offending)
    assert error.span == SourceSpan(start, start + len(offending))


@pytest.mark.parametrize("statement", ["ДобавитьОбработчик", "УдалитьОбработчик"])
@pytest.mark.parametrize(
    "receiver",
    ["КонтекстОтладки", "КонтекстОтладки.Объект", "e1cRuntimeКонтекст.КонтекстОтладки"],
)
def test_grouped_handler_receiver_is_rejected_before_frame_checks(statement, receiver):
    text = f"{statement} X.E, ({receiver}).Принять;"
    error = BslCompiler().compile(text, ref(text))
    assert isinstance(error, CompilationDiagnostic)
    assert error.code == "unexpected_token"
    dot = text.index(".Принять")
    assert error.span == SourceSpan(dot, dot)


@pytest.mark.parametrize("statement", ["ДобавитьОбработчик", "УдалитьОбработчик"])
def test_handler_can_use_an_explicit_frame_field(statement):
    text = f"{statement} X.E, КонтекстОтладки.Объект.Принять;"
    cell = BslCompiler().compile(text, ref(text))
    assert isinstance(cell, CompiledCell)
    assert cell.body.requires_debug_context
    assert cell.body.potential_direct_write_roots == ()
    assert cell.body.template.text == text.replace(
        "КонтекстОтладки", "__Jupyter1C_КонтекстОтладки"
    )


@pytest.mark.parametrize("statement", ["ДобавитьОбработчик", "УдалитьОбработчик"])
def test_handler_named_like_debug_frame_is_a_method(statement):
    text = f"{statement} X.E, e1cRuntimeКонтекст.КонтекстОтладки;"
    cell = BslCompiler().compile(text, ref(text))
    assert isinstance(cell, CompiledCell)
    assert not cell.body.requires_debug_context
    assert cell.body.template.text == text
    assert cell.body.placeholders[-1] == CallPlaceholder(
        ("e1cRuntimeКонтекст", "КонтекстОтладки"),
        SourceSpan(text.index("e1cRuntimeКонтекст"), len(text) - 1),
    )


def test_allowed_method_execute_does_not_mask_body_or_method_errors():
    compiler = BslCompiler()
    prefix = "Процедура P(Код) Выполнить(Код); "
    source = prefix + "КонецПроцедуры\r\nВыполнить(Код);"
    error = compiler.compile(source, ref(source))
    assert error.code == "dynamic_execute"
    assert error.span == SourceSpan(source.rindex("Выполнить"), len(source) - 1)

    source = prefix + "ВызватьИсключение(,А).B; КонецПроцедуры"
    error = compiler.compile(source, ref(source))
    assert error.code == "unexpected_token"
    assert error.span == SourceSpan(source.index(".B"), source.index(".B"))


def test_execute_member_call_is_an_ordinary_call_in_a_mixed_cell():
    source = "Запрос.Выполнить(); Процедура P(Код) Выполнить Код; КонецПроцедуры"
    cell = BslCompiler().compile(source, ref(source))
    assert isinstance(cell, CompiledCell)
    assert cell.body.template.text == "Запрос.Выполнить();"
    assert cell.body.placeholders[0].path == ("Запрос", "Выполнить")
    assert "Выполнить Код;" in cell.declarations[0].executable.text


def test_deep_expression_reports_parser_recursion_at_the_author_cursor():
    depth = sys.getrecursionlimit()
    source = "// 🌍\r\nX=" + "(" * depth + "PrivateName" + ")" * depth + ";"
    source_ref = ref(source)
    compiler = BslCompiler()

    result = compiler.compile(source, source_ref)

    assert isinstance(result, CompilationDiagnostic)
    assert result.source_ref == source_ref
    assert result.code == "parser_recursion_limit"
    assert "nesting" in result.message.lower() and "PrivateName" not in result.message
    assert source.index("(") < result.span.start == result.span.end < source.index("PrivateName")
    assert sys.getrecursionlimit() == depth
    assert isinstance(compiler.compile("X=1;", ref("X=1;")), CompiledCell)


def test_static_public_contract(monkeypatch):
    from onec_runtime.bsl.compilation.cell import syntax

    compiler = BslCompiler()
    calls = []
    original = syntax.tokenize

    def counted(source):
        calls.append(source)
        return original(source)

    monkeypatch.setattr(syntax, "tokenize", counted)
    text = "X=F();\nФункция F() Возврат 1; КонецФункции;\nПроцедура G() F(); КонецПроцедуры"
    source_ref = ref(text, "file:///synthetic-private-marker")
    first = compiler.compile(text, source_ref)
    second = compiler.compile(text, source_ref)
    assert isinstance(first, CompiledCell) and first == second
    assert first is not second
    assert len(calls) == 2
    assert first.source_ref == source_ref
    assert first.visible.text == text
    assert first.declarations[0].source is first.declarations[1].source is first.visible
    assert first.body is not None and len(first.body.placeholders) == 1
    assert first.body.source is first.visible
    assert text not in repr(first) and "synthetic-private-marker" not in repr(first)
    other = compiler.compile(text, ref(text, "other/book", 0))
    assert other.source_ref != first.source_ref and other.visible is not first.visible
    revised = compiler.compile(text, ref(text, source_ref.unit_id, 1))
    assert (
        revised.source_ref != first.source_ref and revised.visible is not first.visible
    )
    for source in ("", " \n", "//x", ";;;", "Процедура H() КонецПроцедуры"):
        assert compiler.compile(source, ref(source)).body is None
    only = compiler.compile("X=1;", ref("X=1;"))
    assert only.body is not None and only.body.placeholders == ()


@pytest.mark.parametrize("other_text", ["X=B;", "X=A;"])
def test_cell_rejects_body_from_another_revision_even_at_equal_length(other_text):
    compiler = BslCompiler()
    cell = compiler.compile("X=A;", ref("X=A;"))
    other = compiler.compile(other_text, ref(other_text, revision=1))
    with pytest.raises(ValueError):
        replace(cell, body=other.body)


def test_diagnostic_requires_immutable_related_spans():
    with pytest.raises(ValueError):
        CompilationDiagnostic("error", "Error", ref("X"), SourceSpan(0, 1), [])


def test_diagnostics_and_input_boundary(monkeypatch):
    compiler = BslCompiler()
    cases = [
        ("X =", "unexpected_token", SourceSpan(3, 3)),
        ("Raise() + X;", "unexpected_token", SourceSpan(8, 8)),
        ('X = "tail', "unterminated_string", SourceSpan(4, 9)),
        (
            "X=1; Функция F() Возврат 0; КонецФункции; КонтекстОтладки=1;",
            "reserved_debug_context",
            None,
        ),
    ]
    for text, code, span in cases:
        failure = compiler.compile(text, ref(text, "file:///synthetic-private-marker"))
        assert isinstance(failure, CompilationDiagnostic)
        assert failure.code == code
        if span:
            assert failure.span == span
        assert "synthetic-private-marker" not in repr(failure)
        assert text not in repr(failure)
    with pytest.raises(ValueError):
        compiler.compile("X=1;", ref("X=2;"))
    import onec_runtime.bsl.compilation.cell.compiler as module

    def fail(*args):
        raise ValueError("internal generation defect")

    monkeypatch.setattr(module, "emit_body", fail)
    with pytest.raises(ValueError, match="internal generation defect"):
        compiler.compile("Y=1;", ref("Y=1;"))


def test_long_left_fold_reaches_both_ends_during_cell_and_method_emission():
    expression = "LeftValue" + "+1" * 2_000 + "+RightValue"
    text = (
        f"X={expression};\n"
        f"Функция F() Возврат {expression}; КонецФункции"
    )
    result = BslCompiler().compile(text, ref(text))
    assert isinstance(result, CompiledCell)
    assert [p.name for p in result.body.placeholders] == ["LeftValue", "RightValue"]
    (method,) = result.declarations
    for name in ("LeftValue", "RightValue"):
        assert f"__Jupyter1C_Переменные.{name}" in method.executable.text
    assert "+1" * 2_000 in method.executable.text


def test_public_long_cells():
    compiler = BslCompiler()
    prefix = "X=1;" * 2000
    text = prefix + "F(,X);"
    result = compiler.compile(text, ref(text))
    assert result.body.placeholders[-1].path == ("F",)
    method = "Процедура P() " + text + " КонецПроцедуры"
    out = compiler.compile(method, ref(method))
    assert "F(,X)" in out.declarations[0].executable.text
    error = prefix + "A.B;"
    failure = compiler.compile(error, ref(error))
    assert failure.code == "unexpected_token"
    assert failure.span == SourceSpan(len(prefix) + 3, len(prefix) + 3)


def test_parallel_parse_of_valid_and_invalid_revisions(monkeypatch):
    from onec_runtime.bsl.language.parser_target import PythonParserTarget

    compiler = BslCompiler()
    barrier = Barrier(3, timeout=10)
    live_parse = PythonParserTarget.parse_tokens_ast
    parsers = []

    def simultaneous(self, tokens, entrypoint):
        parsers.append(self)
        barrier.wait()
        return live_parse(self, tokens, entrypoint)

    monkeypatch.setattr(PythonParserTarget, "parse_tokens_ast", simultaneous)
    sources = ("X=F();", "X=", "Функция P() Возврат G(); КонецФункции")
    refs = tuple(
        ref(source, "same-cell", revision) for revision, source in enumerate(sources)
    )
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(compiler.compile, sources, refs))
    assert len({id(p) for p in parsers}) == 3
    assert len({id(p.generated_parser) for p in parsers}) == 3
    first, error, last = results
    assert first.source_ref == refs[0] and first.visible.text == sources[0]
    assert first.body.placeholders[0].path == ("F",)
    assert isinstance(error, CompilationDiagnostic)
    assert error.source_ref == refs[1] and error.code == "unexpected_token"
    assert error.span == SourceSpan(2, 2)
    assert last.source_ref == refs[2] and last.visible.text == sources[2]
    assert last.declarations[0].name == "P" and last.body is None


def test_real_template_consumer_and_method_placements():
    compiler = BslCompiler()
    text = "F();\nФункция F() Возврат 1; КонецФункции;\nF();"
    cell = compiler.compile(text, ref(text))
    template = cell.body.template
    for receiver in ("W.", "LongWorker."):
        b = SourceTransformBuilder(template.text)
        cursor = 0
        for slot in cell.body.placeholders:
            span = slot.template_span
            b.copy(SourceSpan(cursor, span.start))
            b.synthetic(receiver, Boundary(span.start, "right"))
            b.copy(span)
            cursor = span.end
        b.copy(SourceSpan(cursor, len(template.text)))
        bound = b.finish()
        wrapper = SourceTransformBuilder(bound.text)
        wrapper.synthetic("Header\n", None)
        wrapper.copy(SourceSpan(0, len(bound.text)))
        sent = wrapper.finish()
        chain = (sent.source_map, bound.source_map, template.source_map)
        start = sent.text.rindex("F")
        name = SourceSpan(start, start + 1)
        origin = SourceSpan(text.rindex("F"), text.rindex("F") + 1)
        projection = (
            sent.source_map.project(name)
            .project(bound.source_map)
            .project(template.source_map)
        )
        assert projection.hits == (CopyHit(name, origin),)
        prefix = SourceSpan(start - len(receiver), start)
        join = SourceSpan(prefix.start - 1, prefix.start)
        anchor = Boundary(origin.start, "right")
        assert candidate_chain(chain, origin) == (
            SyntheticHit(join, anchor),
            SyntheticHit(prefix, anchor),
            CopyHit(name, origin),
        )
    method = cell.declarations[0]
    for prefix in ("Header\n", "Long Header\n"):
        physical = prefix + method.executable.text
        i = physical.index("Возврат") - len(prefix)
        keyword = SourceSpan(i, i + len("Возврат"))
        origin = text.index("Возврат")
        assert method.executable.source_map.project(keyword).hits == (
            CopyHit(keyword, SourceSpan(origin, origin + len("Возврат"))),
        )


def test_compiled_insertions_anchor_to_author_tokens():
    text = "F();\nФункция F() Возврат 1; КонецФункции;\nF();"
    cell = BslCompiler().compile(text, ref(text))
    assert isinstance(cell, CompiledCell) and cell.body is not None

    template = cell.body.template
    assert template.text == "F();\nF();"
    join = SourceSpan(4, 5)
    next_operator = Boundary(text.rindex("F"), "right")
    expected_join = SyntheticHit(join, next_operator)
    assert template.source_map.project(join).hits == (expected_join,)
    assert template.source_map.candidates(next_operator) == (
        expected_join,
        CopyHit(Boundary(join.end, "right"), next_operator),
    )
    second_call = SourceSpan(join.end, len(template.text))
    original_call = SourceSpan(next_operator.offset, len(text))
    assert template.source_map.project(second_call).hits == (
        CopyHit(second_call, original_call),
    )
    previous_end = Boundary(4, "left")
    assert template.source_map.candidates(previous_end) == (
        CopyHit(previous_end, previous_end),
    )

    method = cell.declarations[0].executable
    start = method.text.index(" Экспорт")
    export = SourceSpan(start, start + len(" Экспорт"))
    header_end = text.index(") ", text.index("Функция")) + 1
    closing_parenthesis = Boundary(header_end, "left")
    expected_export = SyntheticHit(export, closing_parenthesis)
    assert method.source_map.project(export).hits == (expected_export,)
    assert set(method.source_map.candidates(closing_parenthesis)) == {
        CopyHit(Boundary(export.start, "left"), closing_parenthesis),
        expected_export,
    }
    after_header = Boundary(header_end, "right")
    assert method.source_map.candidates(after_header) == (
        CopyHit(Boundary(export.end, "right"), after_header),
    )


def test_identical_calls_keep_distinct_author_ranges():
    text = "F(); F();"
    cell = BslCompiler().compile(text, ref(text))
    assert isinstance(cell, CompiledCell) and cell.body is not None
    template = cell.body.template
    assert template.text == text
    names = (SourceSpan(0, 1), SourceSpan(5, 6))
    assert tuple(slot.template_span for slot in cell.body.placeholders) == names
    for name in names:
        start = name.start
        call = SourceSpan(start, start + 4)
        expected = (CopyHit(call, call),)
        assert template.source_map.project(call).hits == expected
        assert template.source_map.candidates(call) == expected
        assert template.source_map.project(name).hits == (CopyHit(name, name),)


def test_static_import_does_not_load_legacy_runtime():
    code = (
        "import sys; from onec_runtime.bsl.compilation.cell.compiler import BslCompiler; "
        "parser='onec_runtime.bsl.language.generated_semantic_parser'; "
        "assert parser not in sys.modules; "
        "BslCompiler(); assert parser in sys.modules; "
        "assert 'onec_runtime.bsl.source_maps' not in sys.modules; "
        "assert 'onec_runtime.bsl.semantic_lowering' not in sys.modules; "
        "assert 'onec_runtime.execution' not in sys.modules"
    )
    run = subprocess.run(
        [sys.executable, "-c", code], check=False, capture_output=True, text=True
    )
    assert run.returncode == 0, run.stderr


@pytest.mark.parametrize(
    ("source", "code", "span"),
    [
        ("A.B;", "unexpected_token", SourceSpan(3, 3)),
        ("A[I()];", "unexpected_token", SourceSpan(6, 6)),
        ("(A).B();", "unexpected_token", SourceSpan(0, 0)),
        ("(A.B()).C();", "unexpected_token", SourceSpan(0, 0)),
        ("ВызватьИсключение(A,B)+C;", "unexpected_token", SourceSpan(22, 22)),
        ("КонтекстОтладки;", "unexpected_token", SourceSpan(15, 15)),
        ("X=КонтекстОтладки;", "capture_root_shape", SourceSpan(2, 17)),
    ],
)
def test_first_diagnostic_for_incomplete_or_disallowed_chain(source, code, span):
    error = BslCompiler().compile(source, ref(source))
    assert isinstance(error, CompilationDiagnostic)
    assert (error.code, error.span) == (code, span)


def test_method_source_survives_owner_replacing_compiled_cell():
    compiler = BslCompiler()
    source = "Функция F() Возврат 1; КонецФункции"
    cell = compiler.compile(source, ref(source, "A", 3))
    method = cell.declarations[0]
    updated = "Функция F() Возврат 2; КонецФункции"
    cell = compiler.compile(updated, ref(updated, "A", 4))
    assert cell.visible is not method.source
    assert method.source.ref.revision == 3 and method.source.text == source
    pos = method.executable.text.index("Возврат")
    keyword = SourceSpan(pos, pos + len("Возврат"))
    start = source.index("Возврат")
    assert method.executable.source_map.project(keyword).hits == (
        CopyHit(keyword, SourceSpan(start, start + len("Возврат"))),
    )
