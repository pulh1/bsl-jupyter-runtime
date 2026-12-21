"""Read the access in an expression or statement without traversing its operands."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from onec_runtime.bsl.source.coordinates import SourceSpan

if TYPE_CHECKING:
    from onec_runtime.bsl.language import generated_semantic_parser as ast

    Head = ast.NameRef | ast.MethodCall
    # A marker retains the leading dot for diagnostics. A postfix value exposes
    # the member itself. An index keeps its brackets in both representations.
    Postfix = Head | ast.IndexAccess
    PostfixMarker = ast.MemberAccess | ast.IndexAccess


def identifier(head: Head) -> ast.NameRef:
    """Return the identifier with its original spelling and span, excluding arguments."""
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
    """Return the name written by a direct assignment such as X = V().

    The grammar attaches the value to the last step. In X.Field = V() the
    first step has no value. In X[I] = V() it has both a value and an index.
    Both forms read X to locate the actual target.
    """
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
    """One access shared by expression and statement analysis.

    `root` is the initial name or call. `postfix` lists subsequent members,
    calls and indexes in evaluation order. For R[I].M(X) it holds [I] then
    M(X). For R.M(X)[I] the order is reversed. The expressions I and X are
    separate accesses inside those steps.

    `assignment` retains the whole statement for any write, including a
    write to a member or index. It is absent for reads and standalone calls.
    """

    root: Head
    postfix: tuple[Postfix, ...]
    assignment: ast.SimpleStatement | None

    @property
    def span(self) -> SourceSpan:
        """Cover the complete access, stopping before the assignment operator."""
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
        """Keep the assignment only when it writes the root variable itself."""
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
        """Expose both grammar shapes as the same ordered chain.

        Expressions already store a flat postfix. Statements link steps
        through Next, with each step owning the indexes before the next dot.
        Walk those links iteratively so long chains use constant stack depth.
        """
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
