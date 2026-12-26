import pytest
from worker_cell_cases import cell

from onec_runtime.bsl.compilation.assembly.coordinates import (
    ServiceContribution, SourceContribution, project_layout, project_method,
)
from onec_runtime.bsl.compilation.assembly.layout import assemble_notebook
from onec_runtime.bsl.source.coordinates import SourceSpan
from onec_runtime.bsl.source.mapping import CopyHit, SyntheticHit


@pytest.mark.parametrize("header", ["", "// 🛠 Заголовок\n\n"])
def test_layout_preserves_method_slices(header):
    first = cell('Функция F()\r\nВозврат "🍒";\r\nКонецФункции', "A", 1)
    second = cell("Процедура Два()\rКонецПроцедуры", "B", 2)
    layout = assemble_notebook(first + second, header, "\n\n")
    assert layout.text == (
        header + 'Функция F() Экспорт\nВозврат "🍒";\nКонецФункции\n\n'
        "Процедура Два() Экспорт\nКонецПроцедуры"
    )
    for placement, method in zip(layout.placements, first + second, strict=True):
        assert placement.method is method
        assert layout.text[placement.start:placement.span.end] == method.executable.text


def test_longer_first_method_moves_second():
    first = cell("Функция F() Возврат 1; КонецФункции", "A", 1)
    longer = cell("Функция F() Возврат 12345; КонецФункции", "A", 2)
    second = cell("X=1;\r\nФункция G()\rВозврат 98;\rКонецФункции", "B", 3)
    before = assemble_notebook(first + second, "", "\n")
    after = assemble_notebook(longer + second, "", "\n")
    assert after.placements[1].start == before.placements[1].start + 4
    for layout in (before, after):
        start = layout.text.index("98")
        result = project_method(layout.placements[1], SourceSpan(start, start + 2))
        local = len("Функция G() Экспорт\nВозврат ")
        original = len("X=1;\r\nФункция G()\rВозврат ")
        assert result.hits == (
            CopyHit(SourceSpan(local, local + 2), SourceSpan(original, original + 2)),
        )


def test_mixed_layout_span():
    first, = cell("Процедура F() КонецПроцедуры", "A", 1)
    second, = cell("Процедура G() КонецПроцедуры", "B", 2)
    header = "// helper\n"
    layout = assemble_notebook((first, second), header, "\n\n")
    stop = layout.text.index("G()") + 1
    head, left, gap, right = project_layout(layout, SourceSpan(1, stop))
    assert head.span == SourceSpan(1, len(header))
    assert isinstance(head, ServiceContribution)
    assert isinstance(left, SourceContribution)
    assert left.source is first.source
    assert left.span == layout.placements[0].span
    assert any(isinstance(hit, SyntheticHit) for hit in left.projection)
    assert gap.span == SourceSpan(left.span.end, left.span.end + 2)
    assert isinstance(gap, ServiceContribution)
    assert isinstance(right, SourceContribution)
    assert right.source is second.source
    assert right.span == SourceSpan(gap.span.end, stop)
    assert right.projection.hits[0].origin == SourceSpan(0, len("Процедура G"))


@pytest.mark.parametrize("span", [SourceSpan(0, 0), SourceSpan(0, 1000)])
def test_layout_rejects_invalid_worker_query(span):
    layout = assemble_notebook(cell("Процедура F() КонецПроцедуры", "A", 1), "", "\n")
    with pytest.raises(ValueError):
        project_layout(layout, span)
