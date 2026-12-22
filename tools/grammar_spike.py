from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
root_location = str(ROOT)
if root_location not in sys.path:
    sys.path.insert(0, root_location)

from onec_runtime.bsl.language.lexer import tokenize
from onec_runtime_build.parser_target_development import build_combined_development_target

VISIBLE_CELL = (
    "НДФЛ = Расчет.Ндфл.Посчитать(); "
    "Расчет.Ндфл.ИзменитьРезультат(НДФЛ);"
)


def _node_count(node: object) -> int:
    children = getattr(node, "children", ())
    return 1 + sum(_node_count(child) for child in children if hasattr(child, "children"))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--grammar", type=Path, required=True)
    parser.add_argument("--parsergen-src", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    development = build_combined_development_target(args.grammar, args.parsergen_src)
    target = development.generated_target()
    entrypoints = dict(development.manifest.entrypoints)
    samples = {
        "notebook": VISIBLE_CELL,
        "expression": "Расчет.Ндфл.Посчитать()",
        "statement": "Расчет.Ндфл.ИзменитьРезультат(НДФЛ)",
        "module": (
            "Процедура Пересчитать() Экспорт\n"
            "НДФЛ = Расчет.Ндфл.Посчитать();\n"
            "Расчет.Ндфл.ИзменитьРезультат(НДФЛ);\n"
            "КонецПроцедуры"
        ),
    }
    parsed_samples = {
        name: _node_count(target.parse_tokens_ast(tokenize(source), entrypoints[name]))
        for name, source in samples.items()
    }
    result = {
        "status": "PASS",
        "grammar": str(args.grammar.resolve()),
        "grammar_source_sha256": development.manifest.grammar_source_sha256,
        "parser_identity_sha256": development.manifest.identity_sha256,
        "lookahead": development.manifest.lookahead,
        "entrypoints": entrypoints,
        "validation_warnings": development.validation_warnings,
        "parsed_samples": parsed_samples,
        "visible": VISIBLE_CELL,
    }
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    sys.stdout.buffer.write((rendered + "\n").encode("utf-8"))


if __name__ == "__main__":
    main()
