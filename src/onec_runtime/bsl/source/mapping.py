"""Single-step source maps and projection across compatible transformations.

A segment describes a whole piece of output. A hit describes a match for
one query. In both directions `generated` addresses the output and `origin`
or `anchor` addresses the input. Only the side being searched changes.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from itertools import pairwise
from typing import overload

from .coordinates import Boundary, Query, SourceSpan, _require_int, _require_str

# A synthetic fragment can point to a side of a gap, a nonempty input
# expression, or nothing when it has no connection to the input.
Anchor = Query | None


def _require_span(span: SourceSpan) -> None:
    if type(span) is not SourceSpan or not span.length:
        raise ValueError("expected a nonempty span")


def _check_query(query: Query, length: int | None = None) -> None:
    """Allow an outward-facing boundary at either end, but reject empty spans."""
    # Shifting preserves equality only for the concrete coordinate types.
    if type(query) is Boundary:
        end = query.offset
    elif type(query) is SourceSpan:
        _require_span(query)
        end = query.end
    else:
        raise ValueError("expected a SourceSpan or Boundary")
    if length is not None and end > length:
        raise ValueError("query coordinate out of bounds")


def _check_anchor(anchor: Anchor) -> None:
    if anchor is not None:
        _check_query(anchor)
        if isinstance(anchor, Boundary) and anchor._neighbor < 0:
            raise ValueError("anchor must have a neighbor")


def _start(query: Query) -> int:
    return query.start if isinstance(query, SourceSpan) else query.offset


@dataclass(frozen=True, slots=True)
class CopyHit[Q: Query]:
    """Exact match between `generated` and `origin` for the selected portion.

    Ranges have the same length. Boundaries keep their side across the copy.
    """

    generated: Q
    origin: Q

    def __post_init__(self) -> None:
        _check_query(self.generated)
        _check_query(self.origin)
        if isinstance(self.generated, Boundary):
            if not isinstance(self.origin, Boundary) or self.generated.side != self.origin.side:
                raise ValueError("a copied boundary must preserve its side")
        elif not isinstance(self.origin, SourceSpan) or self.generated.length != self.origin.length:
            raise ValueError("a copied span must preserve its length")

    def _project_through(self: CopyHit[Query], inner: SourceMap) -> tuple[Hit[Query], ...]:
        """Shift each inner match back to its portion of the outer output."""
        delta = _start(self.generated) - _start(self.origin)
        projection: ProjectionResult[Query] = inner.project(self.origin)
        return tuple(
            replace(part, generated=part.generated.shift(delta))
            for part in projection
        )


@dataclass(frozen=True, slots=True)
class DerivedHit:
    """The selected `generated` portion depends on the whole `origin` range.

    Even a single output character or boundary may require the full input
    expression to explain it.
    """

    generated: Query
    origin: SourceSpan

    def __post_init__(self) -> None:
        _check_query(self.generated)
        _require_span(self.origin)

    def _project_through(self, inner: SourceMap) -> tuple[DerivedHit | SyntheticHit, ...]:
        """Keep the same outer range for each contribution to the replacement.

        There is no character-level split to recover. If the replaced text
        included an insertion, that branch keeps its synthetic anchor.
        """
        result: list[DerivedHit | SyntheticHit] = []
        for part in inner.project(self.origin):
            if isinstance(part, SyntheticHit):
                result.append(SyntheticHit(self.generated, part.anchor))
            else:
                result.append(DerivedHit(self.generated, part.origin))
        return tuple(result)


@dataclass(frozen=True, slots=True)
class SyntheticHit:
    """Match in inserted `generated` text with an optional diagnostic `anchor`.

    The anchor explains where the insertion belongs. It makes no claim
    that the input contained the generated characters.
    """

    generated: Query
    anchor: Anchor

    def __post_init__(self) -> None:
        _check_query(self.generated)
        _check_anchor(self.anchor)

    def _project_through(self, inner: SourceMap) -> tuple[SyntheticHit, ...]:
        """Follow the anchor alone. A boundary through Derive becomes a range."""
        if self.anchor is None:
            return (self,)
        return tuple(
            SyntheticHit(self.generated, _input_coordinate(part))
            for part in inner.project(self.anchor)
        )


# Only a copy preserves the query kind in both directions.
type Hit[Q: Query] = CopyHit[Q] | DerivedHit | SyntheticHit


@dataclass(frozen=True, slots=True)
class Copy:
    """A verbatim copy from `origin` to `generated` at a constant offset.

    Both searches clip to the intersection and shift that exact portion.
    """

    generated: SourceSpan
    origin: SourceSpan

    def __post_init__(self) -> None:
        _require_span(self.generated)
        _require_span(self.origin)
        if self.generated.length != self.origin.length:
            raise ValueError("copy must preserve length")

    def project(self, query: Query) -> CopyHit[Query] | None:
        clipped = self.generated.intersect(query)
        if clipped is None:
            return None
        return CopyHit(clipped, clipped.shift(self.origin.start - self.generated.start))

    def candidate(self, query: Query) -> CopyHit[Query] | None:
        clipped = self.origin.intersect(query)
        if clipped is None:
            return None
        return CopyHit(clipped.shift(self.generated.start - self.origin.start), clipped)


@dataclass(frozen=True, slots=True)
class Derive:
    """A nonempty replacement of `origin` by `generated`, possibly of a different length.

    A forward query retains the entire origin. In reverse, any overlap
    with the origin makes the whole replacement a candidate.
    """

    generated: SourceSpan
    origin: SourceSpan

    def __post_init__(self) -> None:
        _require_span(self.generated)
        _require_span(self.origin)

    def project(self, query: Query) -> DerivedHit | None:
        clipped = self.generated.intersect(query)
        return None if clipped is None else DerivedHit(clipped, self.origin)

    def candidate(self, query: Query) -> DerivedHit | None:
        if self.origin.intersect(query) is None:
            return None
        return DerivedHit(self.generated, self.origin)


@dataclass(frozen=True, slots=True)
class Synthetic:
    """A nonempty `generated` insertion with an optional input `anchor`.

    A directed anchor needs a character on the selected side. A range
    anchors the insertion to a whole construct. With no anchor the insertion
    remains visible in forward projections and has no reverse candidate.
    """

    generated: SourceSpan
    anchor: Anchor

    def __post_init__(self) -> None:
        _require_span(self.generated)
        _check_anchor(self.anchor)

    def project(self, query: Query) -> SyntheticHit | None:
        clipped = self.generated.intersect(query)
        return None if clipped is None else SyntheticHit(clipped, self.anchor)

    def candidate(self, query: Query) -> SyntheticHit | None:
        if self.anchor is None or self.anchor.intersect(query) is None:
            return None
        return SyntheticHit(self.generated, self.anchor)


Segment = Copy | Derive | Synthetic


def _input_coordinate(item: Segment | Hit[Query]) -> Anchor:
    return item.anchor if isinstance(item, (Synthetic, SyntheticHit)) else item.origin


def _check_input_bounds(coordinate: Anchor, length: int) -> None:
    if coordinate is None:
        return
    last = coordinate._neighbor if isinstance(coordinate, Boundary) else coordinate.end - 1
    if not 0 <= last < length:
        raise ValueError("input coordinate out of bounds")


def _check_length(length: int) -> None:
    _require_int(length, "map length")
    if length < 0:
        raise ValueError("map length must be nonnegative")


def _ordered_hits(hits: Iterable[Hit[Query]]) -> tuple[Hit[Query], ...]:
    """Remove exact duplicates, preserving discovery order at equal output offsets."""
    return tuple(sorted(dict.fromkeys(hits), key=lambda hit: _start(hit.generated)))


@dataclass(frozen=True, slots=True)
class ProjectionResult[Q: Query]:
    """All contributions to a query in the outermost output.

    Several `hits` may share one output range, including both derived and
    synthetic contributions. Their count alone says nothing about ambiguity.
    `input_length` identifies the extent of the current input even when
    there are no hits, so the next step can still check compatibility.
    """

    hits: tuple[Hit[Q], ...]
    input_length: int

    def __post_init__(self) -> None:
        _check_length(self.input_length)
        if type(self.hits) is not tuple:
            raise ValueError("hits must be an immutable tuple")

    def __iter__(self) -> Iterator[Hit[Q]]:
        return iter(self.hits)

    def __bool__(self) -> bool:
        return bool(self.hits)

    def project(self, inner: SourceMap) -> ProjectionResult[Query]:
        """Follow origins and anchors through the preceding transformation.

        For A → B → C, project a query on C through the B → C map first.
        Passing the A → B map here keeps generated positions in C and
        moves input positions from B to A.
        """
        if self.input_length != inner.output_length:
            raise ValueError("coordinate chain lengths do not agree")
        hits = _ordered_hits(part for hit in self for part in hit._project_through(inner))
        return ProjectionResult(hits, inner.input_length)


@dataclass(frozen=True, slots=True)
class SourceMap:
    """One transformation from `input_length` to `output_length` code points.

    `segments` cover the output in order, exactly once. The input can be
    skipped, reordered or copied repeatedly. Omitting input expresses
    deletion, so a completely empty output has no segments.
    """

    input_length: int
    output_length: int
    segments: tuple[Segment, ...]

    def __post_init__(self) -> None:
        """Check coverage and coalesce copies contiguous in both texts."""
        _check_length(self.input_length)
        _check_length(self.output_length)
        if type(self.segments) is not tuple:
            raise ValueError("segments must be an immutable tuple")
        cursor = 0
        normalized: list[Segment] = []
        for segment in self.segments:
            if type(segment) not in (Copy, Derive, Synthetic):
                raise ValueError("map requires segments")
            if segment.generated.start != cursor:
                raise ValueError("segments must provide ordered full output coverage")
            _check_input_bounds(_input_coordinate(segment), self.input_length)
            cursor = segment.generated.end

            # Output adjacency is proven above. Only a continuous input run
            # represents the same exact copy across an emission boundary.
            previous = normalized[-1] if normalized else None
            if (
                isinstance(previous, Copy)
                and isinstance(segment, Copy)
                and previous.origin.end == segment.origin.start
            ):
                normalized[-1] = Copy(
                    SourceSpan(previous.generated.start, segment.generated.end),
                    SourceSpan(previous.origin.start, segment.origin.end),
                )
            else:
                normalized.append(segment)
        if cursor != self.output_length:
            raise ValueError("segments must cover all output")
        if len(normalized) != len(self.segments):
            object.__setattr__(self, "segments", tuple(normalized))

    @overload
    def project(self, query: SourceSpan) -> ProjectionResult[SourceSpan]: ...

    @overload
    def project(self, query: Boundary) -> ProjectionResult[Boundary]: ...

    def project(self, query: Query) -> ProjectionResult[Query]:
        """Find the input contributions to a nonempty output span or boundary.

        Search by the selected character so a boundary at a join picks
        exactly one segment. An outward-facing boundary has no match.
        """
        _check_query(query, self.output_length)
        first = query._neighbor if isinstance(query, Boundary) else query.start
        index = bisect_right(self.segments, first, key=lambda segment: segment.generated.end)
        hits: list[Hit[Query]] = []
        for i in range(index, len(self.segments)):
            segment = self.segments[i]
            hit = segment.project(query)
            if hit is None:
                break
            hits.append(hit)
            if isinstance(query, Boundary) or segment.generated.end >= query.end:
                break
        return ProjectionResult(tuple(hits), self.input_length)

    @overload
    def candidates(self, query: SourceSpan) -> tuple[Hit[SourceSpan], ...]: ...

    @overload
    def candidates(self, query: Boundary) -> tuple[Hit[Boundary], ...]: ...

    def candidates(self, query: Query) -> tuple[Hit[Query], ...]:
        """Return output placements matching the input in generated order.

        Copies may yield several placements on one line. Derived ranges
        and synthetic anchors retain their kinds for the caller to interpret.
        """
        _check_query(query, self.input_length)
        return tuple(
            hit for segment in self.segments if (hit := segment.candidate(query)) is not None
        )


def candidate_chain(outer_to_inner: tuple[SourceMap, ...], original: Query) -> tuple[Hit[Query], ...]:
    """Find final placements of `original` across a nonempty chain of maps.

    Supply maps in projection order, from final output back to original
    input. Search in reverse order to find candidate output coordinates.
    Then project those coordinates forward through the supplied tuple to
    distinguish contributions that a replacement combined into one range.
    """
    if not outer_to_inner:
        raise ValueError("coordinate chain must contain at least one transformation")
    for outer, inner in pairwise(outer_to_inner):
        if outer.input_length != inner.output_length:
            raise ValueError("coordinate chain lengths do not agree")
    if len(outer_to_inner) == 1:
        return outer_to_inner[0].candidates(original)

    queries: tuple[Query, ...] = (original,)
    for mapping in reversed(outer_to_inner):
        queries = tuple(dict.fromkeys(
            hit.generated for query in queries for hit in mapping.candidates(query)
        ))
    # A replacement may span several origins and anchors. Reproject to recover
    # the proven ranges, keeping only branches that reached the requested input.
    first, *rest = outer_to_inner
    result: list[Hit[Query]] = []
    for query in queries:
        projection: ProjectionResult[Query] = first.project(query)
        for inner in rest:
            projection = projection.project(inner)
        for hit in projection:
            coordinate = _input_coordinate(hit)
            if coordinate is not None and coordinate.intersect(original) is not None:
                result.append(hit)
    return _ordered_hits(result)


@dataclass(frozen=True, slots=True)
class MappedSource:
    """Generated `text` paired with its `source_map` to the immediate input."""

    text: str = field(repr=False)
    source_map: SourceMap

    def __post_init__(self) -> None:
        _require_str(self.text, "mapped text")
        if type(self.source_map) is not SourceMap or len(self.text) != self.source_map.output_length:
            raise ValueError("mapped text length does not match source map")


class SourceTransformBuilder:
    """Build text and its single-step map together, in output order.

    `_input` provides the text for exact copies. Each entry of `_parts`
    pairs an emitted fragment with its segment. All origins and anchors
    refer to the unchanged input, regardless of earlier emissions.
    """

    def __init__(self, input_text: str) -> None:
        _require_str(input_text, "input text")
        self._input = input_text
        self._parts: list[tuple[str, Segment]] = []

    @property
    def output_length(self) -> int:
        """Offset at which the next emitted fragment will begin."""
        return self._parts[-1][1].generated.end if self._parts else 0

    def _generated(self, text: str) -> SourceSpan:
        _require_str(text, "output fragment")
        start = self.output_length
        return SourceSpan(start, start + len(text))

    def _append(self, text: str, segment: Segment) -> None:
        _check_input_bounds(_input_coordinate(segment), len(self._input))
        self._parts.append((text, segment))

    def copy(self, origin: SourceSpan) -> None:
        """Copy a checked input range. Empty ranges contribute no segment."""
        if type(origin) is not SourceSpan or origin.end > len(self._input):
            raise ValueError("copy span out of bounds")
        if origin.length:
            text = self._input[origin.start:origin.end]
            self._append(text, Copy(self._generated(text), origin))

    def derive(self, text: str, origin: SourceSpan) -> None:
        """Emit a nonempty replacement. To delete input, skip it instead."""
        self._append(text, Derive(self._generated(text), origin))

    def synthetic(self, text: str, anchor: Anchor) -> None:
        """Insert nonempty service text, optionally tied to an input location."""
        self._append(text, Synthetic(self._generated(text), anchor))

    def finish(self) -> MappedSource:
        """Return a snapshot with adjacent exact copies normalized by SourceMap."""
        text = "".join(text for text, _ in self._parts)
        segments = tuple(segment for _, segment in self._parts)
        return MappedSource(text, SourceMap(len(self._input), self.output_length, segments))
