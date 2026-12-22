# BSL sources, language and static compilation

`BslCompiler.compile(source, source_ref)` returns a `CompiledCell` or a
`CompilationDiagnostic`. Common modules use `parse_module(source)` and
`compile_module(syntax, available)`. Both pipelines are static. The session owner
retains compiled results and supplies any available module names.

## Ownership and dependencies

The table lists allowed project dependencies. Rows may use their own layer.
Keep the module graph acyclic, including local and type-only imports.

| Owner | Responsibility | May also import |
| --- | --- | --- |
| `source/coordinates.py` | Spans, directed boundaries, physical lines and offsets | No project modules |
| `source/artifacts.py` | Source identity, revision, digest and exact original text | `source.coordinates` |
| `source/mapping.py` | Segments, maps, hits, projections, builder and mapped text | `source.coordinates` |
| `language/` | Lexer, generated grammar, access syntax, parser cursor, entrypoint dispatch and module syntax | `source` |
| `compilation/cell/` | Cell syntax, lexical ownership, emission and static results | `language`, `source` |
| `compilation/module/` | Server preprocessing, module syntax, lexical dependencies and emission | `language`, `source` |
| `compilation/assembly/` | Notebook method placement and projection of Worker coordinates | `compilation.cell.compiled_cell`, `compilation.module.compiled_module`, `source` |

Import the owning module directly. Keep package initializers lightweight. The
lazy exports in `bsl/__init__.py` serve external consumers. Using them inside
these layers can reintroduce a runtime dependency.

Flat modules here still serve the previous Worker, catalog and diagnostic paths.
They may consume the static packages. Keep dependencies in that direction.
Do not restore deleted modules or add compatibility shims for the old pipeline.
Session state, binding against live names, Worker generations,
platform diagnostics, RDBG and clients stay outside the static packages.
Keep test helpers in `tests/` and parser generation in `src/onec_runtime_build/`
and `tools/`.

## Invariant ownership

Apply the repository architecture rules to each pipeline stage. Keep one
owner for each guarantee and test the handoffs with real compiler output.

| Owner | Guarantee |
| --- | --- |
| Parser build tools | Entrypoint pairs are valid and unique. Runtime dispatch handles unknown requested productions. |
| Lexer and grammar | Identifier spelling and syntactic shape of accesses. |
| Cell semantics | Lexical ownership, unique method declarations, deduplicated frame writes and call heads. |
| Module syntax | Server-effective tokens and each value, direct call or write in original coordinates. |
| Module semantics and emission | Lexical resolution against available modules, field names and per-method bindings. |
| Assembly | Positions of ready methods and all contributions to a Worker span, including separators. |
| Emission | Each placeholder names the intended root or complete call head and records its actual template offsets. |
| Source transform builder | Each copy emits the exact input slice. |
| Source map | Segment coverage, coordinate bounds and valid projections. Composition checks adjacent lengths. |
| Compiled artifacts | Shared original revision, matching map lengths, immutable collections, ordered nonempty disjoint slots within the template and consistent frame requirements. |

Keep tokens and AST nodes out of result constructors. A downstream artifact
should not reparse slots, compare every copied character or repeat symbol
resolution. Test those properties by compiling representative BSL.

## Contracts to preserve

- Preserve `OriginalSource.text` exactly. Tokens, AST nodes and static diagnostics
  address that revision. Offsets count Unicode code points from zero. Spans are
  half-open. Lines and columns start at one. LF, CRLF and CR each end a physical
  line and a line comment.
- A `SourceMap` describes one transformation. Nonempty segments cover the output
  exactly once. Input ranges may be skipped, repeated or reordered. A skipped
  range represents deletion. Empty output has no segments.
- Query a map with a nonempty span or a directed `Boundary`. A diagnostic may
  carry an empty span. A point anchor needs a neighbor on its selected side.
- The artifact owner orders maps from the observed text to the original.
  Check adjacent lengths even for empty results. Preserve every contribution,
  including mixed derived and synthetic origins. Reverse search returns candidate
  positions. The debugger decides which lines can host breakpoints.
- The LL(2) grammar validates the end of each simple statement. Read expression
  and statement accesses through `language/access.py`. Only a direct name write
  introduces a binding. Member names never introduce independent root reads.
- A runtime process uses one packaged BSL parser build throughout its lifetime.
  Worker reload changes module sources. Changing the parser requires a new
  process. Keep the build identity, manifest and generated file digest in build
  tooling. Runtime dispatch uses the generated entrypoint pairs. Reuse module
  syntax only for the same source text and compatible preprocessing mode.
  Source resolution and frame grouping belong to CAPTURE.
- Parse a cell once with an independent parser cursor. Resolve lexical ownership
  across the whole scope before emission. Leave session-dependent choices in
  the body template as placeholders.
- `compiled_cell.py` owns the structural invariants of the result types.
  `BodyTemplate.source` and every `MethodDecl.source` share the exact
  `CompiledCell.visible` instance. Their maps address that entire revision,
  including after method extraction and newline normalization.
  `compiler.py` translates lexer and parser errors. `semantics.py` reports
  violations at their source spans. Worker assembly places executable
  methods separately.

## Verification

Run these from the repository root. Start with the affected group.

- Dependencies and clean imports — `uv run python -m pytest tests/unit/test_bsl_architecture.py tests/unit/test_bsl_runtime_import_closure.py -q`
- Coordinates and maps — `uv run python -m pytest tests/unit/test_bsl_source_coordinates.py -q`
- Cell compiler — `uv run python -m pytest tests/unit/test_bsl_static_syntax.py tests/unit/test_bsl_static_semantics.py tests/unit/test_bsl_body_template.py tests/unit/test_bsl_worker_method_emission.py tests/unit/test_bsl_static_compiler.py -q`
- Language and packaging — `uv run python -m pytest tests/unit/test_bsl_combined_grammar.py tests/unit/test_bsl_parser_regressions.py tests/unit/test_bsl_generated_packaging.py tests/unit/test_module_syntax.py -q`
- Common modules and layout — `uv run python -m pytest tests/unit/test_worker_module_syntax.py tests/unit/test_worker_module_compilation.py tests/unit/test_worker_assembly.py -q`

Regenerate the parser only with `uv run python tools/generate_bsl_semantic_parser.py --write`.
Verify both generated code and `grammar/bsl-server-strict.manifest.json` with `uv run python tools/generate_bsl_semantic_parser.py --check`.
Use the pinned parser generator under `tests/fixtures/parsergen` by default.

When a layer changes, update this table and the dependency tests together.
The AST checks cover direct imports and literal dynamic imports. The clean
process tests check what actually loads. Follow the repository guidance for
the offline suite and opt-in live acceptance.
