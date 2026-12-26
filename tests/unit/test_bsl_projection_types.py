"""Run with pytest and a type checker to verify both sides of exact copies."""
from typing import assert_type

from onec_runtime.bsl.source.coordinates import Boundary, SourceSpan
from onec_runtime.bsl.source.mapping import Copy, CopyHit, SourceMap


def test_exact_copy_preserves_query_kind_in_both_directions() -> None:
    mapping = SourceMap(5, 3, (Copy(SourceSpan(0, 3), SourceSpan(2, 5)),))
    span, = mapping.project(SourceSpan(0, 2))
    assert isinstance(span, CopyHit)
    assert assert_type(span.origin, SourceSpan) == SourceSpan(2, 4)
    reverse, = mapping.candidates(SourceSpan(2, 4))
    assert isinstance(reverse, CopyHit)
    assert assert_type(reverse.generated, SourceSpan) == SourceSpan(0, 2)

    boundary, = mapping.project(Boundary(1, "left"))
    assert isinstance(boundary, CopyHit)
    assert assert_type(boundary.origin, Boundary) == Boundary(3, "left")
    back, = mapping.candidates(Boundary(3, "left"))
    assert isinstance(back, CopyHit)
    assert assert_type(back.generated, Boundary) == Boundary(1, "left")
