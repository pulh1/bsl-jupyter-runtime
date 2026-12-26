# Repository guidance

## Mandatory architecture rules

All changes in this repository must preserve Clean Architecture and Domain-Driven Design (DDD) invariants.

- Keep dependencies directed toward the domain and use cases. Keep infrastructure, transport, UI and runtime integration details outside the domain. Respect component ownership and the dependency rules in nested `AGENTS.md` files.
- Treat package boundaries as boundaries of responsibility and knowledge. Identify which package owns each decision. Keep its rules and the state needed to make that decision with the owner. Other packages may rely on the guarantees of its public contract.
- Pass only the facts and operations the receiving package needs for its own decisions. When behavior depends on a choice owned elsewhere, have the owner resolve it and supply the result or an operation bound to the selected context. Do not make the recipient interpret another package's internal modes, lifecycle or routing rules.
- Use the domain vocabulary of the owning context. Give each invariant one owner. Enforce it where the relevant data is created or changed. Consumers of trusted internal results must not repeat the producer's checks. They enforce the new relationships they introduce.
- Before adding a defensive check, identify a production path that can violate the invariant and the component responsible for it. Validate external inputs at the trust boundary. A hypothetical hand-built object or a test that bypasses the producer is insufficient reason to repeat its work in production.
- Test guarantees at their owner and exercise handoffs through the real producer and consumer. Avoid passing intermediate state downstream solely to repeat earlier checks.
- During design, implementation and review, check dependency direction, logical dependencies across packages and the affected domain invariants. If changing one package's internal policy while preserving its contract would require changes in another package, identify the leaked decision and move it back to its owner. Cover changes to domain invariants and cross-package guarantees with focused tests.

Obtain separate, explicit approval from the user **before** implementing each deviation. Identify the invariant, the affected code, the reason and consequences, and a compliant alternative. General task approval, an existing violation or a previous exception does not authorize another deviation.

## Redesign and reuse across all components

Apply these rules during design, implementation and review throughout the repository.

- Derive responsibilities, boundaries and dependency direction from agreed requirements, verified platform or protocol behavior and the invariants each component owns. Reconsider the existing decomposition whenever the architecture changes.
- Existing code, design documents and synthetic tests describe previous choices. Their existence alone does not establish a requirement. Identify the guarantee each mechanism protects and a real scenario that needs it. Preserve agreed behavior and explicit compatibility commitments. Do not assume internal compatibility or a parallel legacy path is required.
- Reuse proven algorithms, code and test scenarios where they fit the target design. Split mixed responsibilities and move each part to its owner. Justify any retained architectural mechanism independently, including callbacks, queues, synchronization and intermediate state passed across boundaries.
- In review, distinguish confirmed requirements from assumptions and implementation constraints. Check the guarantee at its new owner and across the affected boundary. Component instructions about an existing implementation still apply when maintaining it. For a replacement, carry forward its required guarantees and follow the agreed target design.

## Component ownership and verification

This repository contains runtime core, the 1C extension, Jupyter, MCP, and VS Code. Keep product behavior in the component that owns it: `src/onec_runtime` for execution and state, `onec/OnecInteractiveRuntime` for extension BSL and metadata, `packages/jupyter` for notebook integration, `packages/mcp` for agent transport, and `packages/vscode` for editor integration. Check nested `AGENTS.md` before editing a component. After bootstrap, each live session has one owner of RDBG traffic and one event reader shared by MAIN and CAPTURE. The existing runtime enforces this through its arbiter and route-specific executors.

The checked-in notebooks under `notebooks/demo/ZUP` target **ЗУП КОРП 3.1.38.92** with a data snapshot dated **01.08.2021**. Treat those as separate version and data facts. The notebook under `notebooks/demo/UT` targets **УТ 11.6.1.61** and derives its period from the infobase data. Generated acceptance notebooks belong in `tests/fixtures/notebooks`; regenerate them with the corresponding `tools/build_*_notebook.py` script and keep outputs/execution counts empty.

Never commit real 1C infobases, exported customer configuration, credentials, raw live evidence, or local paths from a run. Small reviewed regression fixtures under `tests/fixtures` may contain only the fields a test needs. `artifacts/`, `.runtime/`, `.venv/`, and `node_modules/` are local outputs. Run focused tests first; `uv run python -m pytest tests/unit -q` is an offline gate, not full live acceptance. Live 1C tests and notebook runs are opt-in, require an installed platform and disposable infobase, and must keep evidence outside the repository. Report which live gates actually ran and distinguish a verified `PASS` from an incompatible or skipped prerequisite. Parser-generator checks use the pinned source in `tests/fixtures/parsergen`; `ONEC_PARSERGEN_SRC` is an optional override.
