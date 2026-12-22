"""Compact, immutable method signatures and coordinates of a parsed BSL module."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
import re

from onec_runtime.bsl.source.coordinates import SourceSpan


@dataclass(frozen=True, slots=True)
class MethodSyntaxInfo:
    name: str
    span: SourceSpan
    parameters: tuple[str, ...]
    start_line: int
    end_line: int

    def __post_init__(self) -> None:
        if type(self.name) is not str or not self.name:
            raise ValueError("method name must be non-empty")
        if type(self.span) is not SourceSpan or self.span.start == self.span.end:
            raise ValueError("method span must be a non-empty SourceSpan")
        if type(self.parameters) is not tuple or any(
            type(name) is not str or not name for name in self.parameters
        ):
            raise TypeError("parameters must be a tuple of non-empty strings")
        if (
            type(self.start_line) is not int
            or type(self.end_line) is not int
            or self.start_line < 1
            or self.end_line < self.start_line
        ):
            raise ValueError("method lines must be a positive inclusive interval")


@dataclass(frozen=True, slots=True)
class ModuleSyntaxIndex:
    """Method signatures and physical line ranges for one exact source text."""

    source_sha256: str
    methods: tuple[MethodSyntaxInfo, ...]

    def __post_init__(self) -> None:
        if type(self.source_sha256) is not str or re.fullmatch(
            r"[0-9a-f]{64}", self.source_sha256
        ) is None:
            raise ValueError("source_sha256 must be a lowercase hexadecimal SHA-256")
        if type(self.methods) is not tuple or any(
            type(method) is not MethodSyntaxInfo for method in self.methods
        ):
            raise TypeError("methods must be a tuple of MethodSyntaxInfo")
        for previous, current in zip(self.methods, self.methods[1:]):
            if (
                current.span.start < previous.span.end
                or current.start_line < previous.end_line
            ):
                raise ValueError("methods must be ordered and non-overlapping")

    def method_at_line(self, line: int) -> MethodSyntaxInfo | None:
        """Find the unique method at a one-based line; ambiguous lines return None."""
        if type(line) is not int or line < 1:
            raise ValueError("line must be a positive integer")
        position = bisect_right(self.methods, line, key=lambda method: method.start_line) - 1
        if position >= 0 and line <= self.methods[position].end_line:
            # Character spans are disjoint, but adjacent methods can share a
            # line. Ordered intervals make the immediate predecessor sufficient
            # to detect ambiguity, even when several methods occupy one line.
            if position > 0 and line <= self.methods[position - 1].end_line:
                return None
            return self.methods[position]
        return None


__all__ = ["MethodSyntaxInfo", "ModuleSyntaxIndex"]
