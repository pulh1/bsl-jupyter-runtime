"""Lexical ownership, access forms and author-coordinate rules for static cells."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from enum import Enum, auto
from typing import TYPE_CHECKING, cast

from onec_runtime.bsl.compilation.cell.compiled_cell import CompilationDiagnostic
from onec_runtime.bsl.compilation.cell.syntax import ParsedCell, children, walk_nodes
from onec_runtime.bsl.language.access import (
    Access,
    direct_target,
    identifier,
    postfix_value,
)
from onec_runtime.bsl.source.coordinates import SourceSpan

if TYPE_CHECKING:
    from typing import Protocol

    from onec_runtime.bsl.compilation.cell.syntax import Expression, MethodDeclaration
    from onec_runtime.bsl.language import generated_semantic_parser as ast
    from onec_runtime.bsl.language.access import Postfix, PostfixMarker

    Argument = Expression | ast.OmittedArgument

    class ReportError(Protocol):
        def __call__(
            self,
            code: str,
            message: str,
            span: SourceSpan,
            related: tuple[SourceSpan, ...] = (),
            /,
        ) -> None: ...


_FRAME = "контекстотладки"
_SERVICE = "e1cruntimeконтекст"
_MESSAGES = {"сообщить", "message"}


class AccessRootKind(Enum):
    """What the compiler knows about the first name before session binding."""

    METHOD_NAME = auto()  # Unqualified call or handler name, still unresolved.
    LOCAL = auto()  # Parameter or variable bound within this method.
    NOTEBOOK = auto()  # Variable bound anywhere in the cell body.
    FREE = auto()  # Lookup depends on the environment at execution time.
    FRAME = auto()  # Explicit reference to the debug frame via КонтекстОтладки.


class AccessRole(Enum):
    """Syntactic position of the whole access, independent of root ownership."""

    VALUE = auto()  # Expression operand, including arguments and index expressions.
    TARGET = auto()  # Left side of an assignment, possibly a member or index.
    STATEMENT = auto()  # Call used as a standalone statement.
    HANDLER = auto()  # Second operand of AddHandler or RemoveHandler.
    EVENT = auto()  # First operand of AddHandler or RemoveHandler.


@dataclass(frozen=True, slots=True, repr=False)
class CallHead:
    """The part of a call or handler name that can be bound as a unit.

    For A.B(X).C(), `path` is ("A", "B") in the author's spelling and
    `span` covers A.B in the original cell, including any intervening trivia.
    Arguments and later steps remain available for independent edits.
    """

    path: tuple[str, ...]
    span: SourceSpan

    @property
    def qualified(self) -> bool:
        """A receiver precedes the name. Its identity is still unknown."""
        return len(self.path) > 1


@dataclass(frozen=True, slots=True, repr=False)
class AccessUse:
    """One occurrence of an access in its lexical and syntactic context.

    `access` describes the chain itself. `root_kind` classifies its first
    name and `role` describes how the enclosing statement uses the chain.
    `call_head` is present only when a name path reaches a call or handler.

    `outer_postfix` holds steps applied outside grouping parentheses, from
    inside out. In ((R.A)[I]).B, .A belongs to the access and [I], .B are
    outer steps. I has a separate use with its own context.
    """

    access: Access
    root_kind: AccessRootKind
    role: AccessRole
    call_head: CallHead | None
    outer_postfix: tuple[PostfixMarker, ...]

    @property
    def first_evaluated_postfix(self) -> Postfix | None:
        """Find the first access on the root, including steps outside parentheses.

        In a handler designator, R.M names a method on R. Only R.X.M
        reads a field X first, including when written as (R.X).M.
        """
        from onec_runtime.bsl.language import generated_semantic_parser as ast

        if self.access.postfix:
            first = self.access.postfix[0]
        elif self.outer_postfix:
            first = postfix_value(self.outer_postfix[0])
        else:
            return None

        if (
            self.role is AccessRole.HANDLER
            and isinstance(first, ast.NameRef)
            and len(self.access.postfix) + len(self.outer_postfix) == 1
        ):
            return None
        return first

    @property
    def is_message_call(self) -> bool:
        """Intercept Сообщить() and Message() only as unqualified calls."""
        return self.access.root_is_call and self.access.root_name.casefold() in _MESSAGES


@dataclass(frozen=True, slots=True, repr=False)
class CellAnalysis:
    """Facts for emission, independent of the current notebook session.

    `accesses[part.ordinal]` holds the occurrences in one top-level part,
    including an empty tuple for a part without accesses.
    `requires_debug_context` records whether the body needs a debug frame.
    `potential_direct_write_roots` lists frame fields assigned directly,
    once per case-insensitive name in first-write order. Control flow may
    skip any of these writes.
    """

    accesses: tuple[tuple[AccessUse, ...], ...]
    requires_debug_context: bool
    potential_direct_write_roots: tuple[str, ...]


def _variable_binding_sites(root: object) -> Iterator[tuple[str, SourceSpan]]:
    """Yield each binding's spelling and enclosing span, including repeats.

    Parameters, local declarations, direct writes and loop variables bind
    names. A write to R.X or R[I] relies on an existing R.
    """
    from onec_runtime.bsl.language import generated_semantic_parser as ast

    for node in walk_nodes(root):
        if isinstance(node, ast.Parameter):
            yield cast(str, node.Name), node.span
        elif isinstance(node, ast.LocalVariableDeclaration):
            for name in cast(tuple[str, ...], node.Names):
                yield name, node.span
        elif isinstance(node, ast.SimpleStatement):
            target = direct_target(node)
            if target is not None:
                yield cast(str, target.Name), target.span
        elif isinstance(node, (ast.ForRangeHeader, ast.ForEachHeader)):
            yield cast(str, node.Variable), node.span


def _arguments(call: object) -> tuple[Argument, ...]:
    arguments = cast("ast.CallArguments", call)
    return cast("tuple[Argument, ...]", arguments.Items)


def _access_nodes(
    root: object,
) -> Iterator[tuple[Access, AccessRole, tuple[PostfixMarker, ...]]]:
    """Walk accesses with the role and outer steps inherited from their parent.

    Grouping carries this context to the grouped operand. Arguments and
    indexes start fresh. In (R).M(X[I]), only R receives the outer .M(X[I]).
    Push siblings in reverse order so the stack visits them left to right.
    """
    from onec_runtime.bsl.language import generated_semantic_parser as ast

    stack: list[tuple[object, AccessRole, tuple[PostfixMarker, ...]]] = [
        (root, AccessRole.VALUE, ())
    ]
    while stack:
        node, role, outer_postfix = stack.pop()
        if isinstance(node, (ast.SimpleStatement, ast.AccessChain)):
            access = Access.from_node(node)
            if isinstance(node, ast.SimpleStatement):
                role = (
                    AccessRole.TARGET
                    if access.assignment is not None
                    else AccessRole.STATEMENT
                )
            yield access, role, outer_postfix
            # AccessStep and MemberAccess are parts of this same access.
            # Only actual arguments, indexes and the RHS contain nested reads.
            stack.extend(
                (c, AccessRole.VALUE, ()) for c in reversed(tuple(children(node)))
            )
            continue
        if isinstance(node, (ast.AddHandlerStatement, ast.RemoveHandlerStatement)):
            stack.append((node.Handler, AccessRole.HANDLER, ()))
            stack.append((node.Event, AccessRole.EVENT, ()))
            continue
        if isinstance(node, ast.RaiseCallParameters) and node.Postfix:
            # Only the grouped operand receives the postfix. Indexes, arguments
            # and the expression tail remain independent reads.
            postfix = cast("tuple[PostfixMarker, ...]", node.Postfix)
            stack.append((node.Tail, AccessRole.VALUE, ()))
            stack.extend((p, AccessRole.VALUE, ()) for p in reversed(postfix))
            if node.First is not None:
                stack.append((node.First, AccessRole.VALUE, postfix))
            continue
        if isinstance(node, ast.ParenthesizedExpression):
            postfix = cast("tuple[PostfixMarker, ...]", node.Postfix)
            stack.extend((p, AccessRole.VALUE, ()) for p in reversed(postfix))
            stack.append((node.Value, role, postfix + outer_postfix))
            continue
        # A computed handler contributes values. Preserve the existing event
        # context across composite expressions until an access consumes it.
        nested_role = AccessRole.EVENT if role is AccessRole.EVENT else AccessRole.VALUE
        stack.extend((c, nested_role, ()) for c in reversed(tuple(children(node))))


def _call_head(access: Access, *, designator: bool) -> CallHead | None:
    """Follow names up to the first call or the final handler name.

    R.M()[I] has the head R.M. In R[I].M() the index interrupts the name
    path before a call is reached. A handler designator can end in R.M
    without parentheses.
    """
    from onec_runtime.bsl.language import generated_semantic_parser as ast

    root = identifier(access.root)
    path = [cast(str, root.Name)]
    if access.root_is_call or (designator and not access.postfix):
        return CallHead(path=tuple(path), span=root.span)

    for i, member in enumerate(access.postfix, start=1):
        if isinstance(member, ast.IndexAccess):
            return None
        name = identifier(member)
        path.append(cast(str, name.Name))
        if isinstance(member, ast.MethodCall) or (designator and i == len(access.postfix)):
            return CallHead(
                path=tuple(path), span=SourceSpan(root.span.start, name.span.end)
            )
    return None


def _root_kind(
    key: str, head: CallHead | None, scope: set[str], *, in_method: bool
) -> AccessRootKind:
    """Classify a case-folded name using the complete scope of this occurrence.

    F() occupies a method position even if a variable F exists. For R.F()
    the receiver R follows variable lookup. Method locals can shadow the
    debug-frame name.
    """
    if head is not None and not head.qualified:
        return AccessRootKind.METHOD_NAME
    if in_method and key in scope:
        return AccessRootKind.LOCAL
    if key == _FRAME:
        return AccessRootKind.FRAME
    if key in scope:
        return AccessRootKind.NOTEBOOK
    return AccessRootKind.FREE


def _resolve_accesses(
    root: object, scope: set[str], *, in_method: bool
) -> Iterator[AccessUse]:
    """Combine access shape and lexical ownership without consulting live names."""
    for access, role, outer_postfix in _access_nodes(root):
        head = _call_head(
            access, designator=role is AccessRole.HANDLER and not outer_postfix
        )
        yield AccessUse(
            access=access,
            root_kind=_root_kind(
                access.root_name.casefold(), head, scope, in_method=in_method
            ),
            role=role,
            call_head=head,
            outer_postfix=outer_postfix,
        )


def _literal_is_frame(parsed: ParsedCell, node: Argument) -> bool:
    # Parentheses around a single literal preserve the recognizable key.
    tokens = tuple(parsed.tokens_in(node.span))
    left, right = 0, len(tokens) - 1
    while left < right and tokens[left].type == "(" and tokens[right].type == ")":
        left += 1
        right -= 1
    return (
        left == right
        and tokens[left].type == "STRING"
        and tokens[left].text[1:-1].casefold() == _FRAME
    )


def _protected_access(parsed: ParsedCell, first: Postfix) -> bool:
    """Recognize direct extraction of the debug frame from the service object.

    Besides field and literal-index access, Свойство(key, out) can expose
    the frame. Свойство(key) alone only tests whether the field exists.
    """
    from onec_runtime.bsl.language import generated_semantic_parser as ast

    if isinstance(first, ast.IndexAccess):
        return _literal_is_frame(parsed, cast("Expression", first.Index))
    name = cast(str, identifier(first).Name).casefold()
    if isinstance(first, ast.NameRef):
        return name == _FRAME
    args = _arguments(first.Arguments)
    return (
        name in {"свойство", "property"}
        and len(args) > 1
        and not isinstance(args[1], ast.OmittedArgument)
        and _literal_is_frame(parsed, args[0])
    )


def _check_access(
    parsed: ParsedCell,
    use: AccessUse,
    writes: dict[str, str],
    fail: ReportError,
    *,
    in_method: bool,
) -> bool:
    """Report forbidden frame access and return whether a frame is required.

    Record a possible write for КонтекстОтладки.X = V. A write to
    КонтекстОтладки.X.Y or КонтекстОтладки.X[I] changes a nested value
    without assigning the frame field X itself.
    """
    from onec_runtime.bsl.language import generated_semantic_parser as ast

    first = use.first_evaluated_postfix
    requires_frame = False
    if use.root_kind is AccessRootKind.FRAME:
        if in_method:
            fail(
                "worker_free_debug_context",
                "Worker methods cannot access the debug frame",
                use.access.root_span,
            )
        elif not isinstance(first, ast.NameRef):
            fail(
                "capture_root_shape",
                "Debug frame requires an explicit field",
                use.access.root_span,
            )
        else:
            requires_frame = True
            if use.role is AccessRole.TARGET and len(use.access.postfix) == 1:
                name = cast(str, first.Name)
                writes.setdefault(name.casefold(), name)
    if (
        use.root_kind is AccessRootKind.FREE
        and use.access.root_name.casefold() == _SERVICE
        and first is not None
        and _protected_access(parsed, first)
    ):
        span = first.span
        if not isinstance(first, ast.IndexAccess):
            dot = parsed.token_before(span.start, ".", start=use.access.root_span.end)
            span = SourceSpan(dot.start, span.end)
        fail("protected_debug_context", "Use the explicit debug context", span)
    return requires_frame


def _check_identifiers(parsed: ParsedCell, fail: ReportError) -> None:
    for token in parsed.tokens:
        if token.type == "ID" and token.text.casefold().startswith("__jupyter1c_"):
            fail(
                "reserved_identifier",
                "Reserved compiler identifier",
                token.span,
            )


def _check_body_statements(root: object, fail: ReportError) -> None:
    """Reject dynamic execution at any nesting depth in the notebook body only."""
    from onec_runtime.bsl.language import generated_semantic_parser as ast

    for node in walk_nodes(root):
        if isinstance(node, ast.ExecuteStatement):
            fail("dynamic_execute", "Dynamic execution is not supported", node.span)


def _collect_body_bindings(
    parsed: ParsedCell, root: object, names: set[str], fail: ReportError
) -> None:
    for name, span in _variable_binding_sites(root):
        key = name.casefold()
        names.add(key)
        if key == _FRAME:
            fail(
                "reserved_debug_context",
                "Debug context cannot be declared in the notebook body",
                parsed.identifier_span(span, name),
            )


def _register_method(
    parsed: ParsedCell,
    decl: MethodDeclaration,
    first_method_spans: dict[str, SourceSpan],
    fail: ReportError,
) -> set[str]:
    """Remember the first declaration for diagnostics and collect this method's locals."""
    name = cast(str, decl.Name)
    key = name.casefold()
    span = parsed.identifier_span(decl.span, name)
    if key in first_method_spans:
        fail(
            "duplicate_method",
            "Duplicate method declaration",
            span,
            (first_method_spans[key],),
        )
    else:
        first_method_spans[key] = span
    if key in _MESSAGES:
        fail("reserved_message_method", "Reserved message method", span)
    return {local.casefold() for local, _ in _variable_binding_sites(decl)}


def _collect_scopes(
    parsed: ParsedCell, fail: ReportError
) -> tuple[set[str], dict[int, set[str]]]:
    """All body parts share one scope. Even duplicate methods have separate locals."""
    first_method_spans: dict[str, SourceSpan] = {}
    body_names: set[str] = set()
    method_scopes: dict[int, set[str]] = {}
    for part in parsed.items:
        decl = part.declaration
        if decl is None:
            _collect_body_bindings(parsed, part.node, body_names, fail)
        else:
            method_scopes[part.ordinal] = _register_method(
                parsed, decl, first_method_spans, fail
            )
    return body_names, method_scopes


def analyze_cell(parsed: ParsedCell) -> CellAnalysis | CompilationDiagnostic:
    """Collect bindings before resolving uses, then return facts or one error.

    A later R = 1 in the body makes even an earlier R.M() refer to the
    notebook variable. Each method has its own scope. Check all parts so
    the earliest offending span wins regardless of which pass found it.
    """
    from onec_runtime.bsl.language import generated_semantic_parser as ast

    errors: list[CompilationDiagnostic] = []

    def fail(
        code: str, message: str, span: SourceSpan, related: tuple[SourceSpan, ...] = ()
    ) -> None:
        errors.append(
            CompilationDiagnostic(
                code=code,
                message=message,
                source_ref=parsed.source.ref,
                span=span,
                related_spans=related,
            )
        )

    _check_identifiers(parsed, fail)
    body_names, method_scopes = _collect_scopes(parsed, fail)

    requires_frame = False
    writes: dict[str, str] = {}
    accesses: list[tuple[AccessUse, ...]] = []
    for part in parsed.items:
        decl = part.declaration
        root = cast(ast.MethodBody, decl.Body).Code if decl is not None else part.node
        in_method = decl is not None
        scope = method_scopes[part.ordinal] if in_method else body_names
        if not in_method:
            _check_body_statements(root, fail)
        records = []
        for use in _resolve_accesses(root, scope, in_method=in_method):
            if _check_access(parsed, use, writes, fail, in_method=in_method):
                requires_frame = True
            records.append(use)
        accesses.append(tuple(records))

    if errors:
        # min preserves rule order when the offending spans coincide.
        return min(errors, key=lambda error: (error.span.start, error.span.end))
    return CellAnalysis(
        accesses=tuple(accesses),
        requires_debug_context=requires_frame,
        potential_direct_write_roots=tuple(writes.values()),
    )
