"""Read Python import edges without executing product modules."""

import ast
from collections.abc import Collection, Iterator
from importlib.util import resolve_name


def imported_modules(
    tree: ast.AST, *, package: str = "", modules: Collection[str] = ()
) -> Iterator[tuple[int, str]]:
    """Yield line and target. Supply package context to resolve relative imports."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level and not package:
                continue
            base = resolve_name("." * node.level + (node.module or ""), package)
            for alias in node.names:
                # A name imported from a package can itself be a module.
                child = f"{base}.{alias.name}"
                yield node.lineno, child if child in modules else base
        elif isinstance(node, ast.Call):
            module = _literal_import(node, package)
            if module is not None:
                yield node.lineno, module


def _literal_import(node: ast.Call, package: str) -> str | None:
    target = node.func
    if not (
        isinstance(target, ast.Name)
        and target.id in {"__import__", "import_module"}
        or isinstance(target, ast.Attribute)
        and target.attr == "import_module"
    ):
        return None
    keywords = {kw.arg: kw.value for kw in node.keywords}
    name = node.args[0] if node.args else keywords.get("name")
    if not isinstance(name, ast.Constant) or not isinstance(name.value, str):
        return None
    if name.value.startswith("."):
        parent = node.args[1] if len(node.args) > 1 else keywords.get("package")
        if isinstance(parent, ast.Constant) and isinstance(parent.value, str):
            package = parent.value
        if package:
            return resolve_name(name.value, package)
    return name.value
