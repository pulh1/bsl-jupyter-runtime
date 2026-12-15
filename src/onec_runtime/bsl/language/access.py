"""Read the access in an expression or statement without traversing its operands."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from onec_runtime.bsl.source.coordinates import SourceSpan

if TYPE_CHECKING:
    from onec_runtime.bsl.language import generated_semantic_parser as ast

    Head = ast.NameRef | ast.MethodCall
    Postfix = Head | ast.IndexAccess
    PostfixMarker = ast.MemberAccess | ast.IndexAccess


def identifier(head: Head) -> ast.NameRef:
    from onec_runtime.bsl.language import generated_semantic_parser as ast

    if isinstance(head, ast.MethodCall):
        return cast(ast.NameRef, head.Callee)
    return head


def postfix_value(marker: PostfixMarker) -> Postfix:
    from onec_runtime.bsl.language import generated_semantic_parser as ast

    if isinstance(marker, ast.MemberAccess):
        return cast("Head", marker.Member)
    return marker


def direct_target(statement: ast.SimpleStatement) -> ast.NameRef | None:
    """Return the name for X = value, excluding member and indexed writes."""
    from onec_runtime.bsl.language import generated_semantic_parser as ast

    first = cast(ast.AccessStep, statement.Head)
    if (
        first.Value is not None
        and not first.Indexes
        and isinstance(first.Head, ast.NameRef)
    ):
        return first.Head
    return None


@dataclass(frozen=True, slots=True, repr=False)
class Access:
    """One access in source order. A statement's RHS is outside the access span."""

    root: Head
    postfix: tuple[Postfix, ...]
    assignment: ast.SimpleStatement | None

    @property
    def span(self) -> SourceSpan:
        last = self.postfix[-1] if self.postfix else self.root
        return SourceSpan(self.root.span.start, last.span.end)

    @property
    def root_name(self) -> str:
        return cast(str, identifier(self.root).Name)

    @property
    def root_span(self) -> SourceSpan:
        """Only the identifier, even when the root is a call."""
        return identifier(self.root).span

    @property
    def direct_assignment(self) -> ast.SimpleStatement | None:
        if self.assignment is not None and direct_target(self.assignment) is not None:
            return self.assignment
        return None

    @property
    def has_index(self) -> bool:
        """Inspect only this chain, excluding arguments and outer expressions."""
        from onec_runtime.bsl.language import generated_semantic_parser as ast

        return any(isinstance(item, ast.IndexAccess) for item in self.postfix)

    @property
    def root_is_call(self) -> bool:
        from onec_runtime.bsl.language import generated_semantic_parser as ast

        return isinstance(self.root, ast.MethodCall)

    @classmethod
    def from_node(cls, node: ast.SimpleStatement | ast.AccessChain) -> Access:
        from onec_runtime.bsl.language import generated_semantic_parser as ast

        if isinstance(node, ast.AccessChain):
            markers = cast("tuple[PostfixMarker, ...]", node.Postfix)
            return cls(
                root=cast("Head", node.Root),
                postfix=tuple(postfix_value(marker) for marker in markers),
                assignment=None,
            )

        step = cast(ast.AccessStep, node.Head)
        root = cast("Head", step.Head)
        postfix: list[Postfix] = []
        while True:
            postfix.extend(cast(tuple[ast.IndexAccess, ...], step.Indexes))
            if step.Next is None:
                break
            step = cast(ast.AccessStep, step.Next)
            postfix.append(cast("Head", step.Head))
        return cls(
            root=root,
            postfix=tuple(postfix),
            assignment=node if step.Value is not None else None,
        )
