# Runtime core

Keep runtime state, operation lifecycle, RDBG capture, BSL compilation, Worker generations, and value materialization here. Frontends must call public runtime contracts. Core must not import Jupyter, MCP, or VS Code packages. In the existing runtime, one post-bootstrap controller and `RdbgArbiter` own execution after `RuntimeSession.start()`. `runtime_models.py` owns public reply/status types. `capture_evaluation_models.py` and `capture_transfer_models.py` own CAPTURE data contracts.

Apply the [repository redesign rules](../../AGENTS.md) when replacing this execution path. In the target design each `DebuggerPort` call represents one complete logical operation. `RdbgSession` owns protocol progress, polling and correlation. Return a single outcome including confirmed effects and any uncertainty. Do not invoke application callbacks for protocol stages or require a command to resume polling.

Preserve single-writer operation semantics and capture fences. CAPTURE inspection requires the exact operation, route, frame, and target to remain valid. A detached waiter, failed cell, or elapsed poll interval does not prove target loss; do not report Stop success or mark the target lost without confirmed exit evidence. Changes to diagnostics, stack frames, or materialization must preserve private-data redaction and bounded results. For a behavior change, run focused `tests/unit` cases and relevant integration contract tests; live 1C qualification remains opt-in.

For BSL package boundaries, source-map invariants and focused checks, see [bsl/AGENTS.md](bsl/AGENTS.md). `bsl/language/generated_semantic_parser.py` is generated. Use `tools/generate_bsl_semantic_parser.py` and the configured parser-generator source; do not hand-edit the generated file.
