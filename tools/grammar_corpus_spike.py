from __future__ import annotations

import argparse
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
root_location = str(ROOT)
if root_location not in sys.path:
    sys.path.insert(0, root_location)

from onec_runtime.bsl.language.lexer import tokenize
from onec_runtime_build.parser_target_development import build_combined_development_target
from tools.support.corpus import preprocess_server_source, select_module_sample


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--grammar", type=Path, required=True)
    parser.add_argument("--parsergen-src", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--fraction", type=float, default=0.10)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    started = monotonic()
    selection = select_module_sample(args.source_root, fraction=args.fraction)
    development = build_combined_development_target(args.grammar, args.parsergen_src)
    target = development.generated_target()
    entrypoint = dict(development.manifest.entrypoints)["module"]
    results: list[dict[str, object]] = []
    for relative in selection.selected:
        path = args.source_root / Path(relative)
        source_bytes = path.read_bytes()
        source = source_bytes.decode("utf-8-sig", errors="replace")
        try:
            effective = preprocess_server_source(source)
            target.parse_tokens_ast(tokenize(effective), entrypoint)
            status = "PASS"
            error = ""
            effective_sha256 = sha256(effective.encode("utf-8")).hexdigest()
        except Exception as caught:
            status = "FAIL"
            error = f"{type(caught).__name__}: {caught}"
            effective_sha256 = None
        results.append(
            {
                "module": relative,
                "status": status,
                "bytes": len(source_bytes),
                "sha256": sha256(source_bytes).hexdigest(),
                "server_effective_sha256": effective_sha256,
                "error": error,
            }
        )

    passed = sum(result["status"] == "PASS" for result in results)
    rendered = json.dumps(
        {
            "status": "PASS",
            "grammar": str(args.grammar.resolve()),
            "grammar_source_sha256": development.manifest.grammar_source_sha256,
            "parser_identity_sha256": development.manifest.identity_sha256,
            "lookahead": development.manifest.lookahead,
            "entrypoint": entrypoint,
            "validation_warnings": development.validation_warnings,
            "selection": asdict(selection),
            "aggregate": {
                "selected": len(results),
                "parsed": passed,
                "failed": len(results) - passed,
                "parse_rate": passed / len(results) if results else 1.0,
                "duration_s": monotonic() - started,
            },
            "modules": results,
        },
        ensure_ascii=False,
        indent=2,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered + "\n", encoding="utf-8")
    sys.stdout.buffer.write((rendered + "\n").encode("utf-8"))


if __name__ == "__main__":
    main()
