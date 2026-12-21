"""Text coordinates and physical lines shared by all BSL consumers."""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass
from typing import Literal, overload


def _require_int(value: object, name: str) -> None:
    if type(value) is not int:
        raise ValueError(f"{name} must be an integer")


def _require_str(value: object, name: str, *, nonempty: bool = False) -> None:
    if type(value) is not str or (nonempty and not value):
        raise ValueError(f"{name} must be a string" + (" and must not be empty" if nonempty else ""))


@dataclass(frozen=True, slots=True, order=True)
class SourceSpan:
    """Half-open range [start, end) in Unicode code points, counted from zero.

    Equal endpoints mark a position, useful for diagnostics and insertions.
    Map queries at a position use a Boundary to select a side explicitly.
    """

    start: int
    end: int

    def __post_init__(self) -> None:
        _require_int(self.start, "span start")
        _require_int(self.end, "span end")
        if self.start < 0 or self.end < self.start:
            raise ValueError("span must be a nonnegative half-open interval")

    @property
    def length(self) -> int:
        return self.end - self.start

    @overload
    def intersect(self, other: SourceSpan) -> SourceSpan | None: ...

    @overload
    def intersect(self, other: Boundary) -> Boundary | None: ...

    def intersect(self, other: Query) -> Query | None:
        """Return the shared characters or directed boundary. Touching spans share none."""
        if isinstance(other, Boundary):
            return other.intersect(self)
        start, end = max(self.start, other.start), min(self.end, other.end)
        return SourceSpan(start, end) if start < end else None

    def shift(self, delta: int) -> SourceSpan:
        _require_int(delta, "offset delta")
        return SourceSpan(self.start + delta, self.end + delta)


@dataclass(frozen=True, slots=True)
class Boundary:
    """One side of a gap at `offset` in the text.

    `side` selects the character at offset - 1 (left) or offset (right).
    At the gap A|B these choices follow A and B respectively, even when
    they come from different parts of the input.
    """

    offset: int
    side: Literal["left", "right"]

    def __post_init__(self) -> None:
        _require_int(self.offset, "boundary offset")
        if self.offset < 0 or type(self.side) is not str or self.side not in ("left", "right"):
            raise ValueError("invalid boundary")

    @property
    def _neighbor(self) -> int:
        """Offset of the character on the selected side, possibly outside the text."""
        return self.offset - 1 if self.side == "left" else self.offset

    def intersect(self, other: Query) -> Boundary | None:
        """Match a span containing the selected neighbor or the same directed gap."""
        if isinstance(other, Boundary):
            return self if self == other else None
        return self if other.start <= self._neighbor < other.end else None

    def shift(self, delta: int) -> Boundary:
        _require_int(delta, "offset delta")
        return Boundary(self.offset + delta, self.side)


Query = SourceSpan | Boundary


_LINE_END = re.compile(r"\r\n|\r|\n")


def next_physical_line_break(source: str, start: int) -> SourceSpan | None:
    """Return the first whole line break ending strictly after start.

    A search starting on the LF of a CRLF includes the preceding CR.
    """
    if start > 0 and source.startswith("\r\n", start - 1):
        start -= 1
    match = _LINE_END.search(source, start)
    return None if match is None else SourceSpan(match.start(), match.end())


def physical_line_starts(source: str) -> tuple[int, ...]:
    """Include the first line and the empty last line after a trailing break."""
    _require_str(source, "source")
    return (0, *(m.end() for m in _LINE_END.finditer(source)))


class LineIndex:
    """Convert zero-based offsets to one-based physical lines and columns.

    `_line_starts` stores the offset of each line. `_length` is the EOF
    position. Both characters of a CRLF belong to the preceding line and
    have distinct columns, so every offset round-trips, including EOF.
    """

    def __init__(self, source: str) -> None:
        self._line_starts = physical_line_starts(source)
        self._length = len(source)

    def offset_to_line_column(self, offset: int) -> tuple[int, int]:
        if type(offset) is not int or not 0 <= offset <= self._length:
            raise ValueError("offset must be within the source")
        line_index = bisect_right(self._line_starts, offset) - 1
        return line_index + 1, offset - self._line_starts[line_index] + 1

    def line_column_to_offset(self, line: int, column: int) -> int:
        """Accept the position past the last character only on the final line."""
        if type(column) is not int or column < 1:
            raise ValueError("column must be positive")
        span = self.line_range(line)
        offset = span.start + column - 1
        if offset >= span.end and not (line == len(self._line_starts) and offset == self._length):
            raise ValueError("column must be within the source line")
        return offset

    def line_range(self, line: int) -> SourceSpan:
        """Include the physical break if present. The final line may be empty."""
        if type(line) is not int or not 1 <= line <= len(self._line_starts):
            raise ValueError("line must be within the source")
        end = self._line_starts[line] if line < len(self._line_starts) else self._length
        return SourceSpan(self._line_starts[line - 1], end)
