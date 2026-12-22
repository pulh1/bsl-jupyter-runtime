"""Server-effective syntax of an exact common module revision."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, fields
from typing import Literal

from onec_runtime.bsl.compilation.module.preprocessor import select_server_effective_tokens
from onec_runtime.bsl.language import generated_semantic_parser as generated
from onec_runtime.bsl.language.access import Access
from onec_runtime.bsl.language.lexer import KEYWORDS, BslLexError, Token, tokenize
from onec_runtime.bsl.language.module_syntax import MethodSyntaxInfo, ModuleSyntaxIndex
from onec_runtime.bsl.language.parser_target import PythonParserTarget
from onec_runtime.bsl.source.artifacts import OriginalSource
from onec_runtime.bsl.source.coordinates import LineIndex, SourceSpan


@dataclass(frozen=True, slots=True, repr=False)
class Occurrence:
    name: str
    role: Literal["value", "call", "write"]
    span: SourceSpan


@dataclass(frozen=True, slots=True, repr=False)
class Scope:
    declared_names: frozenset[str]
    occurrences: tuple[Occurrence, ...]
    execute: SourceSpan | None

    def free_roots(self, enclosing: frozenset[str]) -> Iterator[Occurrence]:
        """A direct call uses the method namespace. A direct write still needs lookup."""
        bound = self.declared_names | enclosing
        for use in self.occurrences:
            if use.role != "call" and use.name.casefold() not in bound:
                yield use


@dataclass(frozen=True, slots=True, repr=False)
class MethodSyntax:
    info: MethodSyntaxInfo
    name_span: SourceSpan
    exported: bool
    scope: Scope
    declaration_offset: int
    initializer_offset: int


@dataclass(frozen=True, slots=True, repr=False)
class ModuleSyntax:
    source: OriginalSource
    scope: Scope
    methods: tuple[MethodSyntax, ...]
    syntax_index: ModuleSyntaxIndex
    identifiers: tuple[tuple[str, SourceSpan], ...]


def is_identifier(name: str) -> bool:
    """Require one complete BSL name, reserving preprocessor keywords too."""
    try:
        tokens = tokenize(name)
    except BslLexError:
        return False
    return (
        len(tokens) == 1 and tokens[0].type == "ID"
        and tokens[0].text == name and name.upper() not in KEYWORDS
    )


def candidate_names(syntax: ModuleSyntax) -> tuple[str, ...]:
    """Request each potential module once, preserving the first spelling."""
    names: dict[str, str] = {}
    for use in syntax.scope.free_roots(frozenset()):
        names.setdefault(use.name.casefold(), use.name)
    for method in syntax.methods:
        for use in method.scope.free_roots(syntax.scope.declared_names):
            names.setdefault(use.name.casefold(), use.name)
    return tuple(names.values())


def parse_module(source: OriginalSource) -> ModuleSyntax:
    """Keep author offsets throughout preprocessing, parsing and projection."""
    tokens = select_server_effective_tokens(source.text, tuple(tokenize(source.text)))
    root = PythonParserTarget.from_generated().parse_tokens_ast(tokens, "Модуль")
    scope, methods = project_scopes(source.text, root, tokens)
    identifiers: dict[str, SourceSpan] = {}
    for token in tokens:
        if token.type == "ID":
            identifiers.setdefault(token.text.casefold(), token.span)
    return ModuleSyntax(
        source, scope, methods,
        ModuleSyntaxIndex(source.ref.source_sha256, tuple(m.info for m in methods)),
        tuple(identifiers.items()),
    )


_IGNORED = 0
_ONE = 1
_MANY = 2
_HOT = 3

# Every generated dataclass field is explicit: typed semantic child edge,
# direct hot-path responsibility, or intentionally ignored
# scalar/non-fact field. Field order mirrors the generated dataclasses.
_NODE_FIELD_SCHEMA: dict[str, tuple[tuple[str, int], ...]] = {
    "Module": (("Declarations", _MANY), ("Elements", _ONE), ("span", _IGNORED)),
    "ModuleElements": (("Items", _MANY), ("span", _IGNORED)),
    "NotebookCell": (("Elements", _ONE), ("span", _IGNORED)),
    "ModuleVariableDeclaration": (("Variables", _MANY), ("span", _IGNORED)),
    "ModuleVariable": (("Name", _IGNORED), ("Export", _IGNORED), ("span", _IGNORED)),
    "Method": (
        ("Decorations", _MANY), ("Async", _IGNORED),
        ("Declaration", _ONE), ("span", _IGNORED),
    ),
    "ProcedureDeclaration": (
        ("Name", _IGNORED), ("Parameters", _ONE), ("Export", _IGNORED),
        ("Body", _ONE), ("span", _IGNORED),
    ),
    "FunctionDeclaration": (
        ("Name", _IGNORED), ("Parameters", _ONE), ("Export", _IGNORED),
        ("Body", _ONE), ("span", _IGNORED),
    ),
    "MethodBody": (("LocalDeclarations", _MANY), ("Code", _ONE), ("span", _IGNORED)),
    "LocalVariableDeclaration": (("Names", _HOT), ("span", _IGNORED)),
    "ParameterList": (("Items", _MANY), ("span", _IGNORED)),
    "Parameter": (
        ("Decorations", _HOT), ("ByValue", _IGNORED), ("Name", _HOT),
        ("Default", _HOT), ("span", _IGNORED),
    ),
    "SignedConstant": (("Sign", _IGNORED), ("Value", _IGNORED), ("span", _IGNORED)),
    "Decoration": (("Name", _IGNORED), ("Parameters", _ONE), ("span", _IGNORED)),
    "AnnotationParameters": (("Items", _MANY), ("span", _IGNORED)),
    "NamedAnnotationParameter": (("Name", _IGNORED), ("Value", _ONE), ("span", _IGNORED)),
    "PositionalAnnotationParameter": (("Value", _ONE), ("span", _IGNORED)),
    "CodeBlock": (("Items", _MANY), ("span", _IGNORED)),
    "LabeledStatement": (("Label", _IGNORED), ("Statement", _ONE), ("span", _IGNORED)),
    "Label": (("Name", _IGNORED), ("span", _IGNORED)),
    "ContinueStatement": (("span", _IGNORED),),
    "BreakStatement": (("span", _IGNORED),),
    "GotoStatement": (("Label", _IGNORED), ("span", _IGNORED)),
    "IfStatement": (
        ("Condition", _ONE), ("Then", _ONE), ("ElseIf", _MANY),
        ("Else", _ONE), ("span", _IGNORED),
    ),
    "ElseIfClause": (("Condition", _ONE), ("Body", _ONE), ("span", _IGNORED)),
    "ElseClause": (("Body", _ONE), ("span", _IGNORED)),
    "WhileStatement": (("Condition", _ONE), ("Body", _ONE), ("span", _IGNORED)),
    "ForStatement": (("Header", _ONE), ("Body", _ONE), ("span", _IGNORED)),
    "ForEachHeader": (("Variable", _HOT), ("Iterable", _ONE), ("span", _IGNORED)),
    "ForRangeHeader": (
        ("Variable", _HOT), ("Start", _ONE), ("End", _ONE), ("span", _IGNORED),
    ),
    "TryStatement": (("TryBody", _ONE), ("ExceptBody", _ONE), ("span", _IGNORED)),
    "ReturnStatement": (("Value", _ONE), ("span", _IGNORED)),
    "RaiseStatement": (("Parameters", _ONE), ("span", _IGNORED)),
    "RaiseCallParameters": (
        ("First", _ONE), ("Tail", _ONE), ("Rest", _MANY), ("span", _IGNORED),
    ),
    "ContinuedExpression": (
        ("PrefixOperators", _IGNORED), ("Primary", _ONE),
        ("Tail", _ONE), ("span", _IGNORED),
    ),
    "ExpressionTail": (
        ("MultiplicativeOperators", _IGNORED),
        ("MultiplicativeOperands", _MANY),
        ("AdditiveOperators", _IGNORED), ("AdditiveOperands", _MANY),
        ("ComparisonOperators", _IGNORED), ("ComparisonOperands", _MANY),
        ("AndOperands", _MANY), ("OrOperands", _MANY),
        ("span", _IGNORED),
    ),
    "ExecuteStatement": (("Value", _ONE), ("span", _IGNORED)),
    "AddHandlerStatement": (("Event", _ONE), ("Handler", _ONE), ("span", _IGNORED)),
    "RemoveHandlerStatement": (("Event", _ONE), ("Handler", _ONE), ("span", _IGNORED)),
    "AwaitStatement": (("Value", _ONE), ("span", _IGNORED)),
    "SimpleStatement": (("Head", _ONE), ("span", _IGNORED)),
    "AccessStep": (
        ("Head", _ONE), ("Indexes", _MANY), ("Value", _ONE),
        ("Next", _ONE), ("span", _IGNORED),
    ),
    "BinaryExpression": (
        ("Left", _ONE), ("Operator", _IGNORED), ("Right", _ONE), ("span", _IGNORED),
    ),
    "UnaryExpression": (("Operators", _IGNORED), ("Value", _ONE), ("span", _IGNORED)),
    "ParenthesizedExpression": (("Value", _ONE), ("span", _IGNORED)),
    "AccessChain": (("Root", _ONE), ("Postfix", _MANY), ("span", _IGNORED)),
    "MemberAccess": (("Member", _ONE), ("span", _IGNORED)),
    "NameRef": (("Name", _IGNORED), ("span", _IGNORED)),
    "MethodCall": (("Callee", _IGNORED), ("Arguments", _ONE), ("span", _IGNORED)),
    "IndexAccess": (("Index", _ONE), ("span", _IGNORED)),
    "CallArguments": (("Items", _MANY), ("span", _IGNORED)),
    "OmittedArgument": (("span", _IGNORED),),
    "NewExpression": (("Type", _IGNORED), ("Arguments", _ONE), ("span", _IGNORED)),
    "TernaryExpression": (
        ("Condition", _ONE), ("Then", _ONE), ("Else", _ONE),
        ("Postfix", _MANY), ("span", _IGNORED),
    ),
    "ConstantLiteral": (("Value", _IGNORED), ("span", _IGNORED)),
    "RegionDirective": (("Name", _IGNORED), ("span", _IGNORED)),
    "EndRegionDirective": (("span", _IGNORED),),
    "PreprocessorIfDirective": (("Condition", _ONE), ("span", _IGNORED)),
    "PreprocessorElseIfDirective": (("Condition", _ONE), ("span", _IGNORED)),
    "PreprocessorElseDirective": (("span", _IGNORED),),
    "PreprocessorEndIfDirective": (("span", _IGNORED),),
    "UseDirective": (("Library", _ONE), ("span", _IGNORED)),
    "NativeDirective": (("span", _IGNORED),),
    "StackDirective": (("span", _IGNORED),),
    "UsedLibrary": (("Value", _IGNORED), ("span", _IGNORED)),
    "PreprocessorOr": (("First", _ONE), ("Operands", _MANY), ("span", _IGNORED)),
    "PreprocessorAnd": (("First", _ONE), ("Operands", _MANY), ("span", _IGNORED)),
    "PreprocessorNot": (("Value", _ONE), ("span", _IGNORED)),
    "PreprocessorIdentifier": (("Name", _IGNORED), ("span", _IGNORED)),
}


def _validate_node_field_schema(
    ast_classes: Mapping[str, type[object]],
) -> None:
    actual_types = frozenset(ast_classes)
    classified_types = frozenset(_NODE_FIELD_SCHEMA)
    if actual_types != classified_types:
        raise ValueError(
            "generated AST type schema mismatch: "
            f"generated={sorted(actual_types)!r}, "
            f"classified={sorted(classified_types)!r}"
        )
    valid_kinds = {_IGNORED, _ONE, _MANY, _HOT}
    for node_name, node_type in ast_classes.items():
        actual_fields = tuple(field.name for field in fields(node_type))
        classified = _NODE_FIELD_SCHEMA[node_name]
        classified_fields = tuple(field_name for field_name, _kind in classified)
        if actual_fields != classified_fields:
            raise ValueError(
                f"generated AST field schema mismatch for {node_name}: "
                f"generated={actual_fields!r}, classified={classified_fields!r}"
            )
        if any(kind not in valid_kinds for _field_name, kind in classified):
            raise ValueError(f"invalid AST field classification for {node_name}")


_validate_node_field_schema(generated.AST_CLASSES)
_TYPED_CHILD_EDGES: dict[type[object], tuple[tuple[str, int], ...]] = {
    generated.AST_CLASSES[node_name]: tuple(
        (field_name, kind)
        for field_name, kind in field_schema
        if kind in {_ONE, _MANY}
    )
    for node_name, field_schema in _NODE_FIELD_SCHEMA.items()
}


def _collect_scope_facts(
    roots: Iterable[object], declared: Iterable[str] = (),
) -> Scope:
    declared_names = {name.casefold() for name in declared}
    uses: list[Occurrence] = []
    execute = None
    stack = list(reversed(tuple(roots)))
    while stack:
        node = stack.pop()
        if isinstance(node, (generated.SimpleStatement, generated.AccessChain)):
            access = Access.from_node(node)
            role: Literal["value", "call", "write"] = "value"
            if access.root_is_call:
                role = "call"
            elif access.direct_assignment is not None:
                role = "write"
            uses.append(Occurrence(access.root_name, role, access.root_span))
        elif isinstance(node, generated.ExecuteStatement) and execute is None:
            execute = node.span
        elif isinstance(node, generated.Parameter):
            declared_names.add(node.Name.casefold())
            if node.Default is not None:
                stack.append(node.Default)
            stack.extend(reversed(node.Decorations))
        elif isinstance(node, generated.LocalVariableDeclaration):
            declared_names.update(name.casefold() for name in node.Names)
        elif isinstance(node, (generated.ForEachHeader, generated.ForRangeHeader)):
            declared_names.add(node.Variable.casefold())

        # Only chains and statements contribute roots. Follow the operand
        # edges of calls, member calls and indexes separately, in source order.
        for field_name, kind in reversed(_TYPED_CHILD_EDGES[type(node)]):
            child = getattr(node, field_name)
            if child is None:
                continue
            if kind == _ONE:
                stack.append(child)
            elif child:
                stack.extend(reversed(child))

    return Scope(frozenset(declared_names), tuple(uses), execute)


def project_scopes(
    text: str, root: generated.Module, tokens: tuple[Token, ...],
) -> tuple[Scope, tuple[MethodSyntax, ...]]:
    """Extract signatures, insertion points and ungrouped occurrences from one AST."""
    lines = LineIndex(text)
    starts = tuple(token.start for token in tokens)
    statements = []
    methods = []
    for item in root.Elements.Items:
        if not isinstance(item, generated.Method):
            statements.append(item)
            continue
        declaration = item.Declaration
        body = declaration.Body
        parameters = declaration.Parameters
        info = MethodSyntaxInfo(
            name=declaration.Name,
            span=item.span,
            parameters=tuple(p.Name for p in parameters.Items) if parameters else (),
            start_line=lines.offset_to_line_column(item.span.start)[0],
            end_line=lines.offset_to_line_column(item.span.end - 1)[0],
        )
        # The grammar omits the local declaration's semicolon from its span.
        initializer = body.span.start
        if body.LocalDeclarations:
            last = body.LocalDeclarations[-1].span.end
            initializer = tokens[bisect_left(starts, last)].end
        methods.append(MethodSyntax(
            info=info,
            name_span=tokens[bisect_left(starts, declaration.span.start) + 1].span,
            exported=declaration.Export is not None,
            scope=_collect_scope_facts((declaration,)),
            declaration_offset=body.span.start,
            initializer_offset=initializer,
        ))
    variables = (v.Name for decl in root.Declarations for v in decl.Variables)
    return _collect_scope_facts(statements, variables), tuple(methods)
