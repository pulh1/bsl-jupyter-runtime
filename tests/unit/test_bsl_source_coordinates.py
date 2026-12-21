import subprocess
import sys
from dataclasses import fields
from itertools import pairwise

import pytest

from onec_runtime.bsl.source.artifacts import (
    OriginalSource,
    SourceRef,
    SourceUnitKind,
    source_sha256,
)
from onec_runtime.bsl.source.coordinates import (
    Boundary,
    LineIndex,
    SourceSpan,
    next_physical_line_break,
)
from onec_runtime.bsl.source.mapping import (
    Copy,
    CopyHit,
    Derive,
    DerivedHit,
    MappedSource,
    ProjectionResult,
    SourceMap,
    SourceTransformBuilder,
    Synthetic,
    SyntheticHit,
    candidate_chain,
)


def test_autonomous_import():
    script = (
        "import sys; import onec_runtime.bsl.source.coordinates; "
        "assert 'onec_runtime.bsl.source.mapping' not in sys.modules; "
        "assert 'onec_runtime.bsl.source.artifacts' not in sys.modules; "
        "import onec_runtime.bsl.source.mapping; "
        "assert 'onec_runtime.bsl.source.artifacts' not in sys.modules; "
        "import onec_runtime.bsl.source.artifacts; "
        "assert 'onec_runtime.bsl.compilation' not in sys.modules; "
        "assert 'onec_runtime.bsl.language' not in sys.modules; "
        "assert 'onec_runtime.bsl.source_maps' not in sys.modules; "
        "assert 'onec_runtime.bsl.semantic_lowering' not in sys.modules; "
        "assert 'onec_runtime.execution' not in sys.modules"
    )
    probe = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=False,
    )
    assert probe.returncode == 0, probe.stderr


def test_ref_and_original_checked_and_private():
    text = "АвторскийТекст = 1;"
    digest = source_sha256(text)
    ref = SourceRef(SourceUnitKind.NOTEBOOK_CELL, "file:///synthetic-secret", 1, digest)
    other = SourceRef(SourceUnitKind.NOTEBOOK_CELL, "other-cell", 1, digest)
    assert ref != other
    source = OriginalSource(ref, text)
    assert source.text is text
    assert "synthetic-secret" not in repr(ref)
    assert text not in repr(source)
    assert "synthetic-secret" not in repr(source)
    with pytest.raises(ValueError):
        OriginalSource(ref, "different")
    with pytest.raises(ValueError):
        SourceRef(SourceUnitKind.NOTEBOOK_CELL, "x", -1, digest)
    with pytest.raises(ValueError):
        SourceRef(SourceUnitKind.NOTEBOOK_CELL, "x", 1, digest.upper())


def test_line_index_physical_lines():
    raw = "A\r\n😀Б\rГ\n"
    ix = LineIndex(raw)
    assert [ix.line_range(i).start for i in range(1,5)] == [0,3,6,8]
    assert ix.offset_to_line_column(4) == (2,2)
    for i in range(len(raw)+1):
        assert ix.line_column_to_offset(*ix.offset_to_line_column(i)) == i
    assert LineIndex("a\u2028b").offset_to_line_column(2) == (1,3)


def test_next_physical_line_break_includes_the_whole_crlf_from_either_character():
    text = "a\r\nb\n"
    crlf, lf = SourceSpan(1, 3), SourceSpan(4, 5)
    assert [next_physical_line_break(text, i) for i in range(len(text) + 1)] == [
        crlf, crlf, crlf, lf, lf, None,
    ]


@pytest.mark.parametrize("ending", ["\r\n", "\r", "\n"])
def test_line_break_and_line_index_agree_at_every_offset(ending):
    text = "😀Б" + ending + "\r\n\rZ"
    end = 2 + len(ending)
    breaks = (SourceSpan(2, end), SourceSpan(end, end + 2), SourceSpan(end + 2, end + 3))
    index = LineIndex(text)
    for offset in range(len(text) + 1):
        expected = next((br for br in breaks if br.end > offset), None)
        assert next_physical_line_break(text, offset) == expected
        line, column = index.offset_to_line_column(offset)
        assert index.line_column_to_offset(line, column) == offset
        if expected is not None:
            assert index.line_range(line).end == expected.end


@pytest.mark.parametrize("other, expected", [
    (SourceSpan(0, 2), SourceSpan(1, 2)),
    (SourceSpan(3, 5), None),
    (SourceSpan(2, 2), None),
    (Boundary(1, "left"), None),
    (Boundary(1, "right"), Boundary(1, "right")),
    (Boundary(2, "left"), Boundary(2, "left")),
    (Boundary(2, "right"), Boundary(2, "right")),
    (Boundary(3, "left"), Boundary(3, "left")),
    (Boundary(3, "right"), None),
])
def test_intersection_is_symmetric_and_translates_with_both_addresses(other, expected):
    span = SourceSpan(1, 3)
    assert span.length == 2
    assert span.intersect(other) == other.intersect(span) == expected
    shifted = span.shift(3).intersect(other.shift(3))
    assert shifted == (None if expected is None else expected.shift(3))
    assert other.shift(3).shift(-3) == other


def test_boundary_intersection_requires_same_side_and_neighbor():
    left, right = Boundary(1, "left"), Boundary(1, "right")
    assert left.intersect(left) == left
    assert left.intersect(right) is right.intersect(left) is None
    assert left.intersect(Boundary(2, "left")) is None
    empty = SourceSpan(1, 1)
    assert empty.length == 0
    assert empty.intersect(left) is right.intersect(empty) is None
    with pytest.raises(ValueError):
        left.shift(-2)
    with pytest.raises(ValueError):
        empty.shift(-2)
    with pytest.raises(ValueError):
        Boundary(0, "both")
    with pytest.raises(ValueError):
        SourceSpan(2, 1)


def test_builder_local_geometry_and_validation():
    builder = SourceTransformBuilder("ab")
    builder.copy(SourceSpan(1, 2))
    builder.synthetic("!", Boundary(1, "left"))
    builder.derive("XX", SourceSpan(0, 1))
    builder.copy(SourceSpan(1, 2))
    output = builder.finish()
    assert tuple(f.name for f in fields(output)) == ("text", "source_map")
    assert output.text == "b!XXb"
    assert output.source_map == SourceMap(2, 5, (
        Copy(SourceSpan(0, 1), SourceSpan(1, 2)),
        Synthetic(SourceSpan(1, 2), Boundary(1, "left")),
        Derive(SourceSpan(2, 4), SourceSpan(0, 1)),
        Copy(SourceSpan(4, 5), SourceSpan(1, 2)),
    ))
    assert output.text not in repr(output)
    with pytest.raises(ValueError):
        MappedSource("x", output.source_map)
    builder.copy(SourceSpan(0, 1))
    assert builder.finish().text == "b!XXba"
    assert output.text == "b!XXb" and output.source_map.output_length == 5


@pytest.mark.parametrize("make", [Copy, Derive, Synthetic, CopyHit, DerivedHit, SyntheticHit])
def test_empty_spans_cannot_be_stored_in_segments_or_hits(make):
    empty, full = SourceSpan(0, 0), SourceSpan(0, 1)
    with pytest.raises(ValueError):
        make(empty, full)
    with pytest.raises(ValueError):
        make(full, empty)


def test_copies_preserve_shape_and_derivations_require_origin_spans():
    span, side = SourceSpan(0, 1), Boundary(1, "left")
    for make in (Copy, CopyHit):
        with pytest.raises(ValueError):
            make(span, SourceSpan(0, 2))
    for make in (Copy, CopyHit, Derive, DerivedHit):
        with pytest.raises(ValueError):
            make(span, side)
    for make in (Copy, CopyHit, Derive, Synthetic):
        with pytest.raises(ValueError):
            make(side, span)
    with pytest.raises(ValueError):
        CopyHit(side, Boundary(0, "right"))
    assert DerivedHit(side, span).origin == span
    assert SyntheticHit(side, None).anchor is None


def test_boundary_subclasses_cannot_lose_their_identity_across_copies():
    class Point(Boundary):
        pass

    span = SourceSpan(0, 1)
    mapping = SourceMap(1, 1, (Copy(span, span),))
    point = Point(0, "right")
    with pytest.raises(ValueError):
        Synthetic(span, point)
    with pytest.raises(ValueError):
        mapping.project(point)
    with pytest.raises(ValueError):
        mapping.candidates(point)


def test_map_checks_lengths_coverage_and_input_coordinates():
    a, b = SourceSpan(0, 1), SourceSpan(1, 2)
    first, second = Copy(a, a), Copy(b, b)
    for segments in ([first, second], (first,), (second,), (second, first), (first, first)):
        with pytest.raises(ValueError):
            SourceMap(2, 2, segments)
    with pytest.raises(ValueError):
        SourceMap(2, 1, (first, second))
    with pytest.raises(ValueError):
        SourceMap(-1, 0, ())
    with pytest.raises(ValueError):
        SourceMap(True, 0, ())
    for segment in (Copy(a, b), Derive(a, b), Synthetic(a, b), Synthetic(a, Boundary(1, "right"))):
        with pytest.raises(ValueError):
            SourceMap(1, 1, (segment,))


def test_map_and_projection_reject_records_from_the_wrong_axis():
    span = SourceSpan(0, 1)
    with pytest.raises(ValueError):
        SourceMap(1, 1, (CopyHit(span, span),))
    with pytest.raises(ValueError):
        ProjectionResult((Copy(span, span),), 1)
    with pytest.raises(ValueError):
        ProjectionResult([CopyHit(span, span)], 1)
    with pytest.raises(ValueError):
        ProjectionResult((CopyHit(span, SourceSpan(1, 2)),), 1)


def test_split_identity_preserves_the_full_derived_origin_in_both_directions():
    a, b, ab = SourceSpan(0, 1), SourceSpan(1, 2), SourceSpan(0, 2)
    split = SourceMap(2, 2, (Copy(a, a), Copy(b, b)))
    whole = SourceMap(2, 2, (Copy(ab, ab),))
    rewrite = SourceMap(2, 1, (Derive(a, ab),))
    expected = (DerivedHit(a, ab),)
    assert rewrite.project(a).project(split).hits == expected
    assert candidate_chain((rewrite, split), a) == expected
    assert candidate_chain((rewrite, split), b) == expected
    assert split == whole


def test_all_partitions_of_a_shifted_copy_preserve_ranges_and_boundary_sides():
    output, origin = SourceSpan(0, 4), SourceSpan(1, 5)
    # Each bit selects a cut between two of the four copied characters.
    for mask in range(8):
        cuts = [0, *(i for i in range(1, 4) if mask & (1 << (i - 1))), 4]
        builder = SourceTransformBuilder("_ABCD_")
        for start, end in pairwise(cuts):
            builder.copy(SourceSpan(start + 1, end + 1))
        result = builder.finish()
        assert result.text == "ABCD"
        assert result.source_map.segments == (Copy(output, origin),)
        for offset in range(1, 4):
            for side in ("left", "right"):
                generated = Boundary(offset, side)
                original = Boundary(offset + 1, side)
                expected = (CopyHit(generated, original),)
                assert result.source_map.project(generated).hits == expected
                assert result.source_map.candidates(original) == expected


def test_adjacent_origins_cannot_hide_a_gap_or_overlap_on_the_output():
    first = Copy(SourceSpan(0, 2), SourceSpan(0, 2))
    for start in (1, 3):
        last = Copy(SourceSpan(start, start + 1), SourceSpan(2, 3))
        with pytest.raises(ValueError):
            SourceMap(3, start + 1, (first, last))


def test_adjacent_rewrites_and_insertions_keep_their_own_provenance():
    a, b = SourceSpan(0, 1), SourceSpan(1, 2)
    first, second = SourceSpan(2, 3), SourceSpan(3, 4)
    mapping = SourceMap(2, 4, (
        Derive(a, a), Derive(b, b), Synthetic(first, a), Synthetic(second, b),
    ))
    assert mapping.candidates(a) == (DerivedHit(a, a), SyntheticHit(first, a))
    assert mapping.candidates(b) == (DerivedHit(b, b), SyntheticHit(second, b))


@pytest.mark.parametrize("source, offset", [("", 0), ("AB", 1), ("AB", 2)])
def test_empty_copy_leaves_no_boundary_evidence(source, offset):
    builder = SourceTransformBuilder(source)
    builder.copy(SourceSpan(offset, offset))
    output = builder.finish()
    assert output == MappedSource("", SourceMap(len(source), 0, ()))
    for side in ("left", "right"):
        assert not output.source_map.project(Boundary(0, side))
        assert output.source_map.candidates(Boundary(offset, side)) == ()
    if source:
        query = SourceSpan(0, len(source))
        assert candidate_chain((output.source_map,), query) == ()


def test_rejected_fragments_leave_builder_unchanged():
    builder = SourceTransformBuilder("ab")
    builder.copy(SourceSpan(0, 1))
    before = builder.finish()
    for span in (Boundary(1, "left"), SourceSpan(3, 3), SourceSpan(1, 3)):
        with pytest.raises(ValueError):
            builder.copy(span)
    for emit in (builder.derive, builder.synthetic):
        with pytest.raises(ValueError):
            emit("", SourceSpan(0, 1))
        with pytest.raises(ValueError):
            emit("!", SourceSpan(1, 1))
        with pytest.raises(ValueError):
            emit("!", SourceSpan(1, 3))
    with pytest.raises(ValueError):
        builder.synthetic("", None)
    assert builder.finish() == before
    assert builder.output_length == 1
    builder.copy(SourceSpan(1, 2))
    assert builder.finish().text == "ab"


@pytest.mark.parametrize("query", [SourceSpan(0, 0), SourceSpan(1, 1), SourceSpan(0, 2),
                                   Boundary(2, "left"), None])
def test_invalid_queries_are_rejected_even_when_there_would_be_no_match(query):
    mapping = SourceMap(1, 1, (Synthetic(SourceSpan(0, 1), None),))
    with pytest.raises(ValueError):
        mapping.project(query)
    with pytest.raises(ValueError):
        mapping.candidates(query)
    with pytest.raises(ValueError):
        candidate_chain((mapping, mapping), query)


@pytest.mark.parametrize("exterior", [Boundary(0, "left"), Boundary(2, "right")])
def test_exterior_boundary_is_a_query_but_cannot_anchor_an_insertion(exterior):
    full = SourceSpan(0, 2)
    mapping = SourceMap(2, 2, (Copy(full, full),))
    assert not mapping.project(exterior)
    assert mapping.candidates(exterior) == ()
    with pytest.raises(ValueError):
        SourceMap(2, 2, (Synthetic(full, exterior),))
    with pytest.raises(ValueError):
        ProjectionResult((SyntheticHit(full, exterior),), 2)
    builder = SourceTransformBuilder("AB")
    with pytest.raises(ValueError):
        builder.synthetic("!", exterior)
    assert builder.output_length == 0


def test_empty_text_has_no_neighbor_on_either_side_of_its_only_boundary():
    empty = SourceMap(0, 0, ())
    assert next_physical_line_break("", 0) is None
    line = LineIndex("").line_range(1)
    assert line == SourceSpan(0, 0)
    with pytest.raises(ValueError):
        empty.project(line)
    with pytest.raises(ValueError):
        empty.candidates(line)
    for side in ("left", "right"):
        boundary = Boundary(0, side)
        assert not empty.project(boundary)
        assert empty.candidates(boundary) == ()
        with pytest.raises(ValueError):
            SourceTransformBuilder("").synthetic("!", boundary)


def test_omitted_input_does_not_contribute_to_seams_or_eof():
    builder = SourceTransformBuilder("ABCDE")
    builder.copy(SourceSpan(3, 3))
    builder.copy(SourceSpan(0, 1))
    builder.copy(SourceSpan(3, 3))
    builder.copy(SourceSpan(1, 2))
    builder.copy(SourceSpan(4, 4))
    mapping = builder.finish().source_map
    assert mapping.segments == (Copy(SourceSpan(0, 2), SourceSpan(0, 2)),)
    for side in (Boundary(1, "left"), Boundary(1, "right"), Boundary(2, "left")):
        exact = CopyHit(side, side)
        assert mapping.project(side).hits == (exact,)
        assert mapping.candidates(side) == (exact,)
    assert mapping.candidates(SourceSpan(2, 5)) == ()
    assert mapping.candidates(Boundary(2, "right")) == ()
    assert mapping.candidates(Boundary(3, "left")) == ()
    assert mapping.candidates(Boundary(4, "right")) == ()
    assert not mapping.project(Boundary(2, "right"))


def test_projection_keeps_axes_distinct_and_checks_every_step_even_without_origin():
    outer = SourceMap(0, 7, (Synthetic(SourceSpan(0, 7), None),))
    inner = SourceMap(3, 0, ())
    query = SourceSpan(5, 7)
    result = outer.project(query)
    assert result and tuple(result) == (SyntheticHit(query, None),)
    assert result.input_length == 0
    empty = outer.project(Boundary(7, "right"))
    assert not empty and empty.hits == ()
    for projection in (empty, result):
        with pytest.raises(ValueError):
            projection.project(outer)
        through = projection.project(inner)
        assert through == ProjectionResult(projection.hits, 3)
        with pytest.raises(ValueError):
            through.project(inner)
    assert candidate_chain((outer, inner), SourceSpan(0, 3)) == ()
    with pytest.raises(ValueError):
        candidate_chain((), SourceSpan(0, 3))
    with pytest.raises(ValueError):
        candidate_chain((inner, outer, inner), SourceSpan(0, 3))


def test_forward_clips_output_and_reverse_preserves_entire_replacements():
    builder = SourceTransformBuilder("ABCDE")
    builder.copy(SourceSpan(1, 4))
    builder.derive("xy", SourceSpan(1, 5))
    builder.synthetic("!? ", SourceSpan(2, 4))
    mapping = builder.finish().source_map
    assert mapping.project(SourceSpan(1, 7)).hits == (
        CopyHit(SourceSpan(1, 3), SourceSpan(2, 4)),
        DerivedHit(SourceSpan(3, 5), SourceSpan(1, 5)),
        SyntheticHit(SourceSpan(5, 7), SourceSpan(2, 4)),
    )
    derived = DerivedHit(SourceSpan(3, 5), SourceSpan(1, 5))
    synthetic = SyntheticHit(SourceSpan(5, 8), SourceSpan(2, 4))
    assert mapping.candidates(SourceSpan(2, 3)) == (
        CopyHit(SourceSpan(1, 2), SourceSpan(2, 3)), derived, synthetic,
    )
    assert mapping.candidates(Boundary(2, "right")) == (
        CopyHit(Boundary(1, "right"), Boundary(2, "right")), derived, synthetic,
    )
    for side, expected in (
        (Boundary(3, "left"), CopyHit(Boundary(3, "left"), Boundary(4, "left"))),
        (Boundary(3, "right"), DerivedHit(Boundary(3, "right"), derived.origin)),
        (Boundary(5, "left"), DerivedHit(Boundary(5, "left"), derived.origin)),
        (Boundary(5, "right"), SyntheticHit(Boundary(5, "right"), synthetic.anchor)),
    ):
        assert mapping.project(side).hits == (expected,)


@pytest.mark.parametrize("side, original_anchor, opposite_anchor", [
    ("left", Boundary(1, "left"), Boundary(2, "right")),
    ("right", Boundary(2, "right"), Boundary(1, "left")),
])
def test_anchor_side_is_preserved_through_deletion(side, original_anchor, opposite_anchor):
    a, b, c = SourceSpan(0, 1), SourceSpan(1, 2), SourceSpan(2, 3)
    builder = SourceTransformBuilder("ABC")
    builder.copy(a)
    builder.copy(c)
    mid = builder.finish()
    assert mid.text == "AC"
    builder = SourceTransformBuilder(mid.text)
    builder.copy(a)
    builder.synthetic("!", Boundary(1, side))
    builder.copy(b)
    sent = builder.finish()
    assert sent.text == "A!C"
    outer, inner = sent.source_map, mid.source_map
    insertion = SyntheticHit(b, original_anchor)
    assert outer.project(b).project(inner).hits == (insertion,)
    assert insertion in candidate_chain((outer, inner), original_anchor)
    assert candidate_chain((outer, inner), opposite_anchor) == (
        CopyHit(opposite_anchor, opposite_anchor),
    )
    assert candidate_chain((outer, inner), b) == ()
    assert candidate_chain((outer, inner), Boundary(1, "right")) == ()
    assert candidate_chain((outer, inner), Boundary(2, "left")) == ()
    assert candidate_chain((outer, inner), a) == (
        (CopyHit(a, a), insertion) if side == "left" else (CopyHit(a, a),)
    )
    assert candidate_chain((outer, inner), c) == (
        (insertion, CopyHit(c, c)) if side == "right" else (CopyHit(c, c),)
    )
    assert outer.project(SourceSpan(0, 3)).project(inner).hits == (CopyHit(a, a), insertion, CopyHit(c, c))


@pytest.mark.parametrize("anchor, expected", [
    (Boundary(1, "left"), Boundary(1, "left")),
    (Boundary(1, "right"), Boundary(2, "right")),
    (None, None),
])
def test_reverse_ranges_preserve_only_selected_sides_of_a_join(anchor, expected):
    a, b, c = SourceSpan(0, 1), SourceSpan(1, 2), SourceSpan(2, 3)
    inner = SourceMap(3, 2, (Copy(a, a), Copy(b, c)))
    outer = SourceMap(2, 1, (Synthetic(a, anchor),))
    hit = SyntheticHit(a, expected)
    assert outer.project(a).project(inner).hits == (hit,)
    for query in (a, b, c, SourceSpan(0, 3)):
        matches = expected is not None and expected.intersect(query) is not None
        assert candidate_chain((outer, inner), query) == ((hit,) if matches else ())


def test_outer_copy_clips_and_shifts_each_inner_fragment_and_exact_side():
    builder = SourceTransformBuilder("abcd")
    builder.copy(SourceSpan(2, 4))
    builder.copy(SourceSpan(0, 2))
    builder.copy(SourceSpan(2, 4))
    mid = builder.finish()
    c = SourceSpan(2, 3)
    assert mid.source_map.candidates(c) == (
        CopyHit(SourceSpan(0, 1), c), CopyHit(SourceSpan(4, 5), c),
    )
    builder = SourceTransformBuilder(mid.text)
    builder.copy(SourceSpan(1, 5))
    sent = builder.finish()
    outer, inner = sent.source_map, mid.source_map
    assert sent.text == "dabc"
    assert outer.project(SourceSpan(0, 4)).project(inner).hits == (
        CopyHit(SourceSpan(0, 1), SourceSpan(3, 4)),
        CopyHit(SourceSpan(1, 4), SourceSpan(0, 3)),
    )
    last = SourceSpan(3, 4)
    assert outer.project(last).project(inner).hits == (CopyHit(last, c),)
    eof = Boundary(4, "left")
    assert outer.project(eof).project(inner).hits == (CopyHit(eof, Boundary(3, "left")),)
    assert candidate_chain((outer, inner), c) == (CopyHit(SourceSpan(3, 4), c),)


def test_boundary_anchor_becomes_a_range_through_derivation():
    origin = SourceSpan(0, 3)
    inner = SourceMap(3, 1, (Derive(SourceSpan(0, 1), origin),))
    builder = SourceTransformBuilder("X")
    builder.synthetic("!", Boundary(0, "right"))
    builder.copy(SourceSpan(0, 1))
    outer = builder.finish().source_map
    expected = (SyntheticHit(SourceSpan(0, 1), origin), DerivedHit(SourceSpan(1, 2), origin))
    assert outer.project(SourceSpan(0, 2)).project(inner).hits == expected
    assert candidate_chain((outer, inner), SourceSpan(1, 2)) == expected
    assert candidate_chain((outer, inner), Boundary(3, "left")) == expected


@pytest.mark.parametrize("outer_type", [Derive, Synthetic])
def test_projection_branches_keep_full_ranges_distinct_from_anchors(outer_type):
    ab, c = SourceSpan(0, 2), SourceSpan(2, 3)
    builder = SourceTransformBuilder("ABC")
    builder.copy(ab)
    builder.synthetic("!", ab)
    builder.derive("x", c)
    builder.copy(ab)
    builder.synthetic("?", None)
    mid = builder.finish()
    output = SourceSpan(0, 4)
    width = len(mid.text)
    outer = SourceMap(width, 4, (outer_type(output, SourceSpan(0, width)),))
    chain = (outer, mid.source_map)
    mapped = DerivedHit if outer_type is Derive else SyntheticHit
    from_a = {mapped(output, ab), SyntheticHit(output, ab)}
    from_c = mapped(output, c)
    hits = outer.project(output).project(mid.source_map).hits
    expected = from_a | {from_c, SyntheticHit(output, None)}
    assert set(hits) == expected and len(hits) == len(expected)
    # A single character of AB still proves the whole AB origin of the rewrite.
    candidates = candidate_chain(chain, SourceSpan(0, 1))
    assert set(candidates) == from_a and len(candidates) == len(from_a)
    assert candidate_chain(chain, c) == (from_c,)
    # Selecting a boundary inside the rewrite must keep it on the output axis.
    boundary = Boundary(2, "left")
    projected = outer.project(boundary).project(mid.source_map)
    assert set(projected) == {
        mapped(boundary, ab), SyntheticHit(boundary, ab),
        mapped(boundary, c), SyntheticHit(boundary, None),
    }


def test_mixed_origin_survives_rewriting_and_moving_the_same_output_range():
    # AB -> A!B -> X -> _X. Only the middle contribution is synthetic.
    a, b = SourceSpan(0, 1), SourceSpan(1, 2)
    before_b = Boundary(1, "right")
    insert = SourceMap(2, 3, (
        Copy(a, a), Synthetic(b, before_b), Copy(SourceSpan(2, 3), b),
    ))
    rewrite = SourceMap(3, 1, (Derive(a, SourceSpan(0, 3)),))
    wrapper = SourceMap(1, 2, (Synthetic(a, None), Copy(b, a)))
    chain = (wrapper, rewrite, insert)
    generated = SourceSpan(1, 2)
    from_a = DerivedHit(generated, a)
    from_b = DerivedHit(generated, b)
    service = SyntheticHit(generated, before_b)
    result = wrapper.project(generated).project(rewrite).project(insert)
    assert len(result.hits) == 3
    assert set(result) == {from_a, service, from_b}
    assert candidate_chain(chain, a) == (from_a,)
    assert set(candidate_chain(chain, b)) == {service, from_b}


def test_outer_eof_and_inner_insertion_at_same_offset_project_differently():
    a, insertion = SourceSpan(0, 1), SourceSpan(1, 2)
    eof = Boundary(1, "left")
    builder = SourceTransformBuilder("ab")
    builder.copy(a)
    builder.synthetic("!", eof)
    builder.copy(SourceSpan(1, 2))
    inner = builder.finish()
    builder = SourceTransformBuilder(inner.text)
    builder.copy(a)
    outer = builder.finish()
    assert (inner.text, outer.text) == ("a!b", "a")
    assert outer.source_map.project(eof).project(inner.source_map).hits == (CopyHit(eof, eof),)
    assert inner.source_map.project(insertion).hits == (SyntheticHit(insertion, eof),)
    assert candidate_chain((outer.source_map, inner.source_map), eof) == (CopyHit(eof, eof),)


def test_derived_over_synthetic_remains_synthetic_even_when_copied_again():
    builder = SourceTransformBuilder("ab")
    builder.copy(SourceSpan(0, 1))
    anchor = Boundary(1, "left")
    builder.synthetic("!", anchor)
    builder.copy(SourceSpan(1, 2))
    template = builder.finish()
    builder = SourceTransformBuilder(template.text)
    builder.derive("XY", SourceSpan(1, 2))
    bound = builder.finish()
    builder = SourceTransformBuilder(bound.text)
    builder.synthetic("Header\n", None)
    builder.copy(SourceSpan(0, 2))
    sent = builder.finish()
    chain = sent.source_map, bound.source_map, template.source_map
    query = SourceSpan(8, 9)
    result = sent.source_map.project(query).project(bound.source_map).project(template.source_map)
    assert result.hits == (SyntheticHit(query, anchor),)
    assert candidate_chain(chain, SourceSpan(0, 1)) == (SyntheticHit(SourceSpan(7, 9), anchor),)
    assert candidate_chain(chain, SourceSpan(1, 2)) == ()


def test_reverse_results_are_ordered_on_the_final_output_after_permutation():
    a, b = SourceSpan(0, 1), SourceSpan(1, 2)
    repeated = SourceMap(1, 2, (Copy(a, a), Copy(b, a)))
    swap = SourceMap(2, 2, (Copy(a, b), Copy(b, a)))
    assert candidate_chain((swap, repeated), a) == (CopyHit(a, a), CopyHit(b, a))
    side = Boundary(1, "left")
    assert candidate_chain((swap, repeated), side) == (
        CopyHit(side, side), CopyHit(Boundary(2, "left"), side),
    )


def test_repeated_copies_need_one_reverse_scan_and_indexed_forward_lookups(monkeypatch):
    original = SourceSpan(0, 1)
    count = 100
    mapping = SourceMap(1, count, tuple(Copy(original.shift(i), original) for i in range(count)))
    identity = SourceMap(1, 1, (Copy(original, original),))
    expected = tuple(CopyHit(original.shift(i), original) for i in range(count))
    # Count segment reads rather than timing the test. Rebuilding a list of all
    # end offsets or scanning from zero for every placement would cost O(n²).
    generated = Copy.generated
    reads = 0

    def counted(segment):
        nonlocal reads
        reads += 1
        return generated.__get__(segment)

    monkeypatch.setattr(Copy, "generated", property(counted))
    assert candidate_chain((mapping,), original) == expected
    direct_reads = reads
    assert mapping.candidates(original) == expected
    assert reads == 2 * direct_reads
    reads = 0
    assert candidate_chain((mapping, identity), original) == expected
    assert reads < 20 * count
