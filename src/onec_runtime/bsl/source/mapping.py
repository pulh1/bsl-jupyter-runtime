"""Single-step source maps and projection across compatible transformations."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from itertools import pairwise

from .coordinates import Boundary, Query, SourceSpan, _require_int, _require_str

Anchor = Query | None


def _require_span(span: SourceSpan) -> None:
    if type(span) is not SourceSpan or not span.length:
        raise ValueError("expected a nonempty span")


def _check_query(query: Query, length: int | None = None) -> None:
    if isinstance(query, Boundary):
        end = query.offset
    else:
        _require_span(query)
        end = query.end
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
class CopyHit:
    generated: Query
    origin: Query

    def __post_init__(self) -> None:
        _check_query(self.generated)
        _check_query(self.origin)
        if isinstance(self.generated, Boundary):
            if not isinstance(self.origin, Boundary) or self.generated.side != self.origin.side:
                raise ValueError("a copied boundary must preserve its side")
        elif not isinstance(self.origin, SourceSpan) or self.generated.length != self.origin.length:
            raise ValueError("a copied span must preserve its length")

    def _project_through(self, inner: SourceMap) -> tuple[Hit, ...]:
        delta = _start(self.generated) - _start(self.origin)
        return tuple(
            replace(part, generated=part.generated.shift(delta))
            for part in inner.project(self.origin)
        )


@dataclass(frozen=True, slots=True)
class DerivedHit:
    generated: Query
    origin: SourceSpan

    def __post_init__(self) -> None:
        _check_query(self.generated)
        _require_span(self.origin)

    def _project_through(self, inner: SourceMap) -> tuple[Hit, ...]:
        result: list[Hit] = []
        for part in inner.project(self.origin):
            if isinstance(part, SyntheticHit):
                result.append(SyntheticHit(self.generated, part.anchor))
            else:
                # A range query through a copy or a derivation always yields a range.
                assert isinstance(part.origin, SourceSpan)
                result.append(DerivedHit(self.generated, part.origin))
        return tuple(result)


@dataclass(frozen=True, slots=True)
class SyntheticHit:
    generated: Query
    anchor: Anchor

    def __post_init__(self) -> None:
        _check_query(self.generated)
        _check_anchor(self.anchor)

    def _project_through(self, inner: SourceMap) -> tuple[Hit, ...]:
        if self.anchor is None:
            return (self,)
        return tuple(
            SyntheticHit(self.generated, _input_coordinate(part))
            for part in inner.project(self.anchor)
        )


Hit = CopyHit | DerivedHit | SyntheticHit


@dataclass(frozen=True, slots=True)
class Copy:
    generated: SourceSpan
    origin: SourceSpan

    def __post_init__(self) -> None:
        _require_span(self.generated)
        _require_span(self.origin)
        if self.generated.length != self.origin.length:
            raise ValueError("copy must preserve length")

    def project(self, query: Query) -> CopyHit | None:
        clipped = self.generated.intersect(query)
        if clipped is None:
            return None
        return CopyHit(clipped, clipped.shift(self.origin.start - self.generated.start))

    def candidate(self, query: Query) -> CopyHit | None:
        clipped = self.origin.intersect(query)
        if clipped is None:
            return None
        return CopyHit(clipped.shift(self.generated.start - self.origin.start), clipped)


@dataclass(frozen=True, slots=True)
class Derive:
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


def _input_coordinate(item: Segment | Hit) -> Anchor:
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


def _ordered_hits(hits: Iterable[Hit]) -> tuple[Hit, ...]:
    return tuple(sorted(dict.fromkeys(hits), key=lambda hit: _start(hit.generated)))


@dataclass(frozen=True, slots=True)
class ProjectionResult:
    """Hits keep the outer output axis. Only their input axis changes at each step.

    Several hits may describe contributions to the same output range.
    A synthetic contribution can coexist with derived ones.
    """

    hits: tuple[Hit, ...]
    input_length: int

    def __post_init__(self) -> None:
        _check_length(self.input_length)
        if type(self.hits) is not tuple:
            raise ValueError("hits must be an immutable tuple")
        for hit in self.hits:
            if type(hit) not in (CopyHit, DerivedHit, SyntheticHit):
                raise ValueError("projection requires hits")
            _check_input_bounds(_input_coordinate(hit), self.input_length)

    def __iter__(self) -> Iterator[Hit]:
        return iter(self.hits)

    def __bool__(self) -> bool:
        return bool(self.hits)

    def project(self, inner: SourceMap) -> ProjectionResult:
        if self.input_length != inner.output_length:
            raise ValueError("coordinate chain lengths do not agree")
        hits = _ordered_hits(part for hit in self for part in hit._project_through(inner))
        return ProjectionResult(hits, inner.input_length)


@dataclass(frozen=True, slots=True)
class SourceMap:
    """One transformation with contiguous copies joined on both axes."""

    input_length: int
    output_length: int
    segments: tuple[Segment, ...]

    def __post_init__(self) -> None:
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

    def project(self, query: Query) -> ProjectionResult:
        """Project a generated range or a single side of a seam to the input."""
        _check_query(query, self.output_length)
        first = query._neighbor if isinstance(query, Boundary) else query.start
        index = bisect_right(self.segments, first, key=lambda segment: segment.generated.end)
        hits: list[Hit] = []
        for i in range(index, len(self.segments)):
            segment = self.segments[i]
            hit = segment.project(query)
            if hit is None:
                break
            hits.append(hit)
            if isinstance(query, Boundary) or segment.generated.end >= query.end:
                break
        return ProjectionResult(tuple(hits), self.input_length)

    def candidates(self, query: Query) -> tuple[Hit, ...]:
        """Find every output placement whose origin or anchor intersects the input."""
        _check_query(query, self.input_length)
        return tuple(
            hit for segment in self.segments if (hit := segment.candidate(query)) is not None
        )


def candidate_chain(outer_to_inner: tuple[SourceMap, ...], original: Query) -> tuple[Hit, ...]:
    """Find final placements, then verify each branch against the original query."""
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
    result: list[Hit] = []
    for query in queries:
        projection = first.project(query)
        for inner in rest:
            projection = projection.project(inner)
        for hit in projection:
            coordinate = _input_coordinate(hit)
            if coordinate is not None and coordinate.intersect(original) is not None:
                result.append(hit)
    return _ordered_hits(result)


@dataclass(frozen=True, slots=True)
class MappedSource:
    text: str = field(repr=False)
    source_map: SourceMap

    def __post_init__(self) -> None:
        _require_str(self.text, "mapped text")
        if type(self.source_map) is not SourceMap or len(self.text) != self.source_map.output_length:
            raise ValueError("mapped text length does not match source map")


class SourceTransformBuilder:
    """Emit one output, retaining only immediate input coordinates."""

    def __init__(self, input_text: str) -> None:
        _require_str(input_text, "input text")
        self._input = input_text
        self._parts: list[tuple[str, Segment]] = []

    @property
    def output_length(self) -> int:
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
        self._append(text, Derive(self._generated(text), origin))

    def synthetic(self, text: str, anchor: Anchor) -> None:
        self._append(text, Synthetic(self._generated(text), anchor))

    def finish(self) -> MappedSource:
        text = "".join(text for text, _ in self._parts)
        segments = tuple(segment for _, segment in self._parts)
        return MappedSource(text, SourceMap(len(self._input), self.output_length, segments))
