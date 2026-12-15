from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile
from hashlib import sha256

import pytest

from onec_runtime.bsl.language.lexer import tokenize
from onec_runtime.bsl.language.parser_artifact_identity import (
    build_parser_artifact_manifest,
    parsergen_package_sha256,
    verify_parser_artifact_manifest,
)
from onec_runtime.bsl.language.parser_target import PythonParserTarget
from onec_runtime_build.parser_target_development import (
    build_combined_development_target,
    replace_generated_section,
)
from tools import generate_bsl_semantic_parser as generator


WORKSPACE = Path(__file__).parents[2]
PARSERGEN_SRC = os.environ.get(
    "ONEC_PARSERGEN_SRC",
    str(WORKSPACE / "tests" / "fixtures" / "parsergen" / "src"),
)
COMBINED_GRAMMAR = WORKSPACE / "grammar" / "bsl-server-strict.grammar"
FULL_ARTIFACT = (
    WORKSPACE / "src" / "onec_runtime" / "bsl" / "language" / "generated_semantic_parser.py"
)
COMMITTED_V2 = '"schema_version":2' in FULL_ARTIFACT.read_text(encoding="utf-8")


@pytest.mark.skipif(
    not PARSERGEN_SRC,
    reason="ONEC_PARSERGEN_SRC is required for parsergen validation tests",
)
def test_fresh_combined_parser_is_direct_and_runtime_only() -> None:
    """Break caught: the combined renderer must not retain a parser VM dependency."""
    rendered = generator.render_generated_module(COMBINED_GRAMMAR).decode("utf-8")

    assert 'PARSERGEN_BACKEND_ID = "python-semantic-direct-v1"' in rendered
    assert "from onec_runtime.bsl.source.coordinates import SourceSpan" in rendered
    assert "import parsergen" not in rendered and "from parsergen" not in rendered
    assert "PRODUCTIONS =" not in rendered
    assert "class _Frame" not in rendered


@pytest.mark.skipif(
    not COMMITTED_V2,
    reason="the schema-2 artifact is written after in-memory combined validation",
)
def test_committed_combined_parser_has_only_combined_provenance() -> None:
    """Break caught: the packaged parser must contain no split-generation residue."""
    text = FULL_ARTIFACT.read_text(encoding="utf-8")
    metadata = text.split("# </parsergen:artifact-metadata>", maxsplit=1)[0]

    for name in (
        "PARSER_ARTIFACT_MANIFEST_JSON",
        "PARSER_IDENTITY_SHA256",
        "GRAMMAR_SOURCE_SHA256",
        "PARSERGEN_PACKAGE_SHA256",
    ):
        assert metadata.count(f"{name} =") == 1
    for forbidden in (
        "SYNTAX_GRAMMAR_SHA256",
        "SEMANTIC_PROFILE_SHA256",
        "semantic_profile",
        "AppendNearestOwner",
        "owner_stack",
        "deferred_queue",
        "import parsergen",
        "from parsergen",
        "PRODUCTIONS =",
        "class _Frame",
    ):
        assert forbidden not in text


def test_parser_artifact_identity_binds_every_combined_codegen_input() -> None:
    """Break caught: changing a combined input must reject cache reuse."""
    manifest = build_parser_artifact_manifest(
        backend_id="python-semantic-direct-v1",
        artifact_role="bsl-server-full",
        grammar_bytes=b"combined\r\n",
        parsergen_package_sha256="1" * 64,
        entrypoints=(("module", "Модуль"),),
        lookahead=1,
        production_names=("Модуль",),
        optimizer_options=(("enabled", True),),
        codegen_options=(("runtime_source_span", True),),
    )

    assert manifest.schema_version == 2
    assert manifest.grammar_source_sha256 == sha256(b"combined\r\n").hexdigest()
    assert "syntax_sha256" not in manifest.to_json()
    assert "semantic_profile_sha256" not in manifest.to_json()
    assert (
        verify_parser_artifact_manifest(manifest.to_json()).identity_sha256
        == manifest.identity_sha256
    )

    baseline = {
        "backend_id": "python-semantic-direct-v1",
        "artifact_role": "bsl-server-full",
        "grammar_bytes": b"combined\r\n",
        "parsergen_package_sha256": "1" * 64,
        "entrypoints": (("module", "Модуль"),),
        "lookahead": 1,
        "production_names": ("Модуль",),
        "optimizer_options": (("enabled", True),),
        "codegen_options": (("runtime_source_span", True),),
    }
    variants = (
        {"backend_id": "python-semantic-direct-v2"},
        {"artifact_role": "alternative-artifact-role"},
        {"grammar_bytes": b"combined\n"},
        {"parsergen_package_sha256": "2" * 64},
        {"entrypoints": (("alternative", "Модуль"),)},
        {"lookahead": 2},
        {"production_names": ("Модуль", "ЭлементыМодуля")},
        {"optimizer_options": (("enabled", False),)},
        {"codegen_options": (("runtime_source_span", False),)},
    )
    for change in variants:
        candidate = build_parser_artifact_manifest(**(baseline | change))
        assert candidate.identity_sha256 != manifest.identity_sha256


def test_parser_artifact_manifest_rejects_schema_one_before_identity_checks() -> None:
    """Break caught: a split-input schema must never be accepted by schema 2 readers."""
    with pytest.raises(ValueError, match="^unsupported parser artifact manifest schema$"):
        verify_parser_artifact_manifest('{"schema_version":1}')


def _rehash(payload: dict) -> str:
    payload.pop("identity_sha256")
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    payload["identity_sha256"] = sha256(encoded.encode()).hexdigest()
    return json.dumps(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("schema_version", 2.0),
        ("lookahead", True),
        ("lookahead", 0),
        ("backend_id", None),
        ("artifact_role", ""),
        ("grammar_source_sha256", "F" * 64),
        ("parsergen_package_sha256", "0" * 63),
        ("production_names", "ABC"),
        ("production_names", ["Модуль", "Модуль"]),
        ("production_names", ["Модуль", 1]),
        ("entrypoints", []),
        ("entrypoints", ["ab"]),
        ("entrypoints", [["module", "Missing"]]),
        ("entrypoints", [["module", "Модуль"], ["module", "БлокНоутбука"]]),
        ("entrypoints", [["module", "Модуль"], ["expression", "Модуль"]]),
        ("optimizer_options", [["flag", True], ["flag", False]]),
        ("codegen_options", [["flag", [True]]]),
        ("codegen_options", [["flag", 1.25]]),
        ("codegen_options", [["flag"]]),
        ("codegen_options", {"flag": True}),
        ("unexpected_field", 0),
    ],
)
def test_recomputed_digest_does_not_bypass_manifest_validation(field, value) -> None:
    from onec_runtime.bsl.language import generated_semantic_parser as generated

    payload = json.loads(generated.PARSER_ARTIFACT_MANIFEST_JSON)
    payload[field] = value
    with pytest.raises(ValueError):
        verify_parser_artifact_manifest(_rehash(payload))


@pytest.mark.parametrize("raw", ["[]", "null", '{"schema_version":2}'])
def test_invalid_manifest_structure_has_a_single_error_contract(raw: str) -> None:
    with pytest.raises(ValueError):
        verify_parser_artifact_manifest(raw)


def test_manifest_round_trip_keeps_the_packaged_bytes_and_optional_package_hash() -> None:
    from onec_runtime.bsl.language import generated_semantic_parser as generated

    raw = generated.PARSER_ARTIFACT_MANIFEST_JSON
    assert verify_parser_artifact_manifest(raw).to_json() == raw
    payload = json.loads(raw)
    payload["parsergen_package_sha256"] = None
    payload["optimizer_options"] = [["z", True], ["a", 2], ["b", "name"]]
    manifest = verify_parser_artifact_manifest(_rehash(payload))
    assert manifest.parsergen_package_sha256 is None
    assert manifest.optimizer_options == (("z", True), ("a", 2), ("b", "name"))
    assert verify_parser_artifact_manifest(manifest.to_json()) == manifest


@pytest.mark.parametrize(
    "change",
    [
        {"lookahead": False},
        {"entrypoints": (("module", "S"), ("expression", "S"))},
        {"entrypoints": (("module", "S"), ("module", "T"))},
        {"codegen_options": (("key", True), ("key", False))},
        {"optimizer_options": (("key", b"value"),)},
        {"production_names": {"S", "T"}},
        {"parsergen_package_sha256": "invalid"},
    ],
)
def test_manifest_builder_rejects_invalid_inputs(change: dict) -> None:
    inputs = {
        "backend_id": "development",
        "artifact_role": "minimal",
        "grammar_bytes": b"test",
        "parsergen_package_sha256": None,
        "entrypoints": (("module", "S"),),
        "production_names": ("S", "T"),
        "lookahead": 1,
        "optimizer_options": (),
        "codegen_options": (),
    }
    with pytest.raises(ValueError):
        build_parser_artifact_manifest(**(inputs | change))


def test_direct_parser_target_rejects_ambiguous_production_dispatch() -> None:
    from onec_runtime.bsl.language import generated_semantic_parser as generated

    original = PythonParserTarget.from_generated().manifest
    with pytest.raises(ValueError, match="entrypoint"):
        ambiguous = replace(original, entrypoints=(("module", "Модуль"), ("expression", "Модуль")))
        PythonParserTarget(generated.GeneratedParser, generated.GeneratedParseError, ambiguous)


def test_missing_or_empty_parsergen_has_no_package_identity(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="parsergen"):
        parsergen_package_sha256(tmp_path)
    package = tmp_path / "parsergen"
    package.mkdir()
    with pytest.raises(ValueError, match="parsergen"):
        parsergen_package_sha256(tmp_path)
    (package / "README.md").write_text("placeholder", encoding="utf-8")
    with pytest.raises(ValueError, match="parsergen"):
        parsergen_package_sha256(tmp_path)


def test_repeated_build_requires_the_exact_imported_parsergen_package(monkeypatch) -> None:
    monkeypatch.setattr(sys, "path", sys.path.copy())
    root = Path(PARSERGEN_SRC).resolve()
    build_combined_development_target(COMBINED_GRAMMAR, root)
    with pytest.raises(RuntimeError, match="parsergen import"):
        build_combined_development_target(COMBINED_GRAMMAR, root.parent)


def test_generator_replaces_exactly_one_marked_section() -> None:
    """Break caught: a parsergen formatting change must not patch arbitrary text."""
    generated = (
        "before\n"
        "# <parsergen:source-span>\n"
        "old content\n"
        "# </parsergen:source-span>\n"
        "after\n"
    )

    assert replace_generated_section(
        generated,
        "source-span",
        "from onec_runtime.bsl.source.coordinates import SourceSpan",
    ) == (
        "before\n"
        "# <parsergen:source-span>\n"
        "from onec_runtime.bsl.source.coordinates import SourceSpan\n"
        "# </parsergen:source-span>\n"
        "after\n"
    )

    with pytest.raises(RuntimeError, match="exactly one"):
        replace_generated_section(
            "# <parsergen:source-span>\n# <parsergen:source-span>\n",
            "source-span",
            "replacement",
        )


@pytest.mark.skipif(
    not COMMITTED_V2,
    reason="the schema-2 artifact is written after in-memory combined validation",
)
def test_from_generated_verifies_the_embedded_schema_two_manifest() -> None:
    """Break caught: the installed target must load its verified combined manifest."""
    from onec_runtime.bsl.language import generated_semantic_parser

    target = PythonParserTarget.from_generated()
    embedded = verify_parser_artifact_manifest(
        generated_semantic_parser.PARSER_ARTIFACT_MANIFEST_JSON
    )

    assert target.manifest == embedded
    assert target.manifest.schema_version == 2
    assert target.manifest.grammar_source_sha256 == sha256(
        COMBINED_GRAMMAR.read_bytes()
    ).hexdigest()


def test_from_generated_requires_an_embedded_manifest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Break caught: an unmarked artifact must not bypass schema-2 verification."""
    from onec_runtime.bsl.language import generated_semantic_parser

    monkeypatch.delattr(
        generated_semantic_parser,
        "PARSER_ARTIFACT_MANIFEST_JSON",
    )

    with pytest.raises(AttributeError, match="PARSER_ARTIFACT_MANIFEST_JSON"):
        PythonParserTarget.from_generated()


def test_from_generated_rejects_an_invalid_embedded_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    from onec_runtime.bsl.language import generated_semantic_parser

    embedded = generated_semantic_parser.PARSER_ARTIFACT_MANIFEST_JSON
    manifest = verify_parser_artifact_manifest(embedded)
    monkeypatch.setattr(
        generated_semantic_parser,
        "PARSER_ARTIFACT_MANIFEST_JSON",
        embedded.replace(manifest.identity_sha256, "0" * 64),
    )

    with pytest.raises(ValueError, match="artifact identity is invalid"):
        PythonParserTarget.from_generated()


@pytest.mark.skipif(
    not PARSERGEN_SRC,
    reason="ONEC_PARSERGEN_SRC is required for parsergen validation tests",
)
def test_generator_embeds_a_verified_consumer_manifest(tmp_path: Path) -> None:
    """Break caught: a generated direct target must expose consumer provenance."""
    grammar = tmp_path / "minimal.grammar"
    grammar.write_text("#Name ::= ID\n<S> ::= @Named Name = #Name\n", encoding="utf-8")

    rendered = generator.build_combined_generated_target(
        grammar,
        {"start": "S"},
        artifact_label="minimal-full",
        runtime_source_span=True,
    ).rendered
    namespace: dict[str, object] = {}
    exec(rendered.decode("utf-8"), namespace)

    manifest = verify_parser_artifact_manifest(
        str(namespace["PARSER_ARTIFACT_MANIFEST_JSON"])
    )
    assert namespace["PARSERGEN_BACKEND_ID"] == "python-semantic-direct-v1"
    assert namespace["PARSER_IDENTITY_SHA256"] == manifest.identity_sha256
    assert namespace["GRAMMAR_SOURCE_SHA256"] == manifest.grammar_source_sha256
    assert manifest.grammar_source_sha256 == sha256(grammar.read_bytes()).hexdigest()
    metadata = rendered.split(b"# </parsergen:artifact-metadata>", maxsplit=1)[0]
    assert b"SYNTAX_GRAMMAR_SHA256" not in metadata
    assert b"SEMANTIC_PROFILE_SHA256" not in metadata


def test_generator_renders_minimal_combined_semantic_grammar(tmp_path: Path) -> None:
    grammar = tmp_path / "minimal.grammar"
    grammar.write_text("#Name ::= ID\n<S> ::= @Named Name = #Name\n", encoding="utf-8")

    rendered = generator.build_combined_generated_target(
        grammar,
        {"start": "S"},
        artifact_label="minimal-full",
        runtime_source_span=True,
    ).rendered

    text = rendered.decode("utf-8")
    assert "class Named:" in text
    assert "GRAMMAR_SOURCE_SHA256" in text
    assert "PARSER_IDENTITY_SHA256" in text
    assert "PARSERGEN_PACKAGE_SHA256" in text
    assert parsergen_package_sha256(Path(PARSERGEN_SRC))


def test_runtime_parser_dispatches_productions_from_the_artifact_manifest(
    tmp_path: Path,
) -> None:
    grammar = tmp_path / "minimal.grammar"
    grammar.write_text("#Name ::= ID\n<S> ::= @Named Name = #Name\n", encoding="utf-8")
    artifact = generator.build_combined_generated_target(
        grammar,
        {"start": "S"},
        artifact_label="minimal-full",
        runtime_source_span=True,
    )
    namespace: dict[str, object] = {}
    exec(artifact.rendered, namespace)
    manifest = verify_parser_artifact_manifest(namespace["PARSER_ARTIFACT_MANIFEST_JSON"])
    target = PythonParserTarget(
        namespace["GeneratedParser"],
        namespace["GeneratedParseError"],
        manifest,
    )

    assert target.parse_tokens_ast(tokenize("Имя"), "S").Name == "Имя"
    with pytest.raises(ValueError, match="Unknown parser entrypoint production 'Модуль'"):
        target.parse_tokens_ast(tokenize("Имя"), "Модуль")


@pytest.mark.skipif(
    not PARSERGEN_SRC,
    reason="ONEC_PARSERGEN_SRC is required for parsergen validation tests",
)
def test_combined_development_target_reports_validator_warnings(
    tmp_path: Path,
) -> None:
    grammar = tmp_path / "bsl-with-unreachable.grammar"
    grammar.write_text(
        COMBINED_GRAMMAR.read_text(encoding="utf-8")
        + "\n<НеиспользуемаяПродукция> ::= ID\n",
        encoding="utf-8",
    )
    target = build_combined_development_target(grammar, Path(PARSERGEN_SRC))

    assert target.validation_warnings == (
        {
            "code": "VAL102",
            "message": "production is unreachable from every entry point",
        },
    )


def test_development_build_rejects_an_invalid_entrypoint(tmp_path: Path) -> None:
    grammar = tmp_path / "minimal.grammar"
    grammar.write_text("#Name ::= ID\n<S> ::= @Named Name = #Name\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="validation failed: .*VAL101"):
        build_combined_development_target(
            grammar, Path(PARSERGEN_SRC), entrypoints={"start": "Missing"},
        )


def test_fresh_generated_targets_have_independent_parser_instances() -> None:
    """A controller-local cursor must not leak into another controller."""
    rendered = generator.render_generated_module(COMBINED_GRAMMAR)
    namespace: dict[str, object] = {}
    exec(rendered.decode("utf-8"), namespace)
    manifest = verify_parser_artifact_manifest(
        str(namespace["PARSER_ARTIFACT_MANIFEST_JSON"])
    )
    first = PythonParserTarget(
        namespace["GeneratedParser"],  # type: ignore[arg-type]
        namespace["GeneratedParseError"],  # type: ignore[arg-type]
        manifest,
    )
    second = first.new_instance()

    assert first.generated_parser is not second.generated_parser
    assert type(first.generated_parser) is type(second.generated_parser)
    assert first.manifest is second.manifest is manifest
    assert first.parse_tokens_ast(tokenize("Результат = 1;"), "БлокНоутбука").Items[0].Head.Head.Name == "Результат"


@pytest.mark.skipif(
    not PARSERGEN_SRC,
    reason="ONEC_PARSERGEN_SRC is required for parsergen validation tests",
)
def test_development_adapter_builds_a_schema_two_combined_target() -> None:
    """Break caught: development compilation must retain one raw grammar identity."""
    development = build_combined_development_target(COMBINED_GRAMMAR, Path(PARSERGEN_SRC))
    target = development.generated_target()

    assert target.manifest is development.manifest
    assert target.manifest.schema_version == 2
    assert target.manifest.grammar_source_sha256 == sha256(
        (WORKSPACE / "grammar" / "bsl-server-strict.grammar").read_bytes()
    ).hexdigest()
    assert target.parse_tokens_ast(tokenize("Результат = 1;"), "БлокНоутбука").Items[0].Head.Head.Name == "Результат"




@pytest.mark.skipif(
    not PARSERGEN_SRC,
    reason="ONEC_PARSERGEN_SRC is required for parsergen drift validation",
)
def test_generator_records_raw_grammar_line_endings_in_its_identity(tmp_path: Path) -> None:
    """Break caught: provenance must distinguish raw inputs before LF parsing."""
    crlf_grammar = tmp_path / "bsl-server-strict-crlf.grammar"
    crlf_grammar.write_bytes(
        COMBINED_GRAMMAR
        .read_bytes()
        .replace(b"\r\n", b"\n")
        .replace(b"\n", b"\r\n")
    )
    rendered = tmp_path / "generated_semantic_parser.py"
    environment = os.environ.copy()
    environment["ONEC_PARSERGEN_SRC"] = str(PARSERGEN_SRC)

    subprocess.run(
        [
            sys.executable,
            str(WORKSPACE / "tools" / "generate_bsl_semantic_parser.py"),
            "--grammar",
            str(crlf_grammar),
            "--output",
            str(rendered),
            "--write",
        ],
        check=True,
        cwd=WORKSPACE,
        env=environment,
    )

    namespace: dict[str, object] = {}
    exec(rendered.read_text(encoding="utf-8"), namespace)
    manifest = verify_parser_artifact_manifest(
        str(namespace["PARSER_ARTIFACT_MANIFEST_JSON"])
    )
    assert manifest.grammar_source_sha256 == sha256(crlf_grammar.read_bytes()).hexdigest()


@pytest.mark.skipif(
    not PARSERGEN_SRC,
    reason="ONEC_PARSERGEN_SRC is required for parsergen drift validation",
)
def test_generator_canonicalizes_parsergen_package_line_endings(tmp_path: Path) -> None:
    """Windows and Linux parsergen checkouts must carry identical provenance."""
    normalized_source = tmp_path / "parsergen-src"
    shutil.copytree(Path(PARSERGEN_SRC) / "parsergen", normalized_source / "parsergen")
    for source in (normalized_source / "parsergen").rglob("*.py"):
        source.write_bytes(
            source.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        )
    baseline = tmp_path / "baseline_semantic_parser.py"
    rendered = tmp_path / "generated_semantic_parser.py"
    environment = os.environ.copy()
    environment["ONEC_PARSERGEN_SRC"] = str(PARSERGEN_SRC)

    subprocess.run(
        [
            sys.executable,
            str(WORKSPACE / "tools" / "generate_bsl_semantic_parser.py"),
            "--grammar",
            str(COMBINED_GRAMMAR),
            "--output",
            str(baseline),
            "--write",
        ],
        check=True,
        cwd=WORKSPACE,
        env=environment,
    )
    environment["ONEC_PARSERGEN_SRC"] = str(normalized_source)

    subprocess.run(
        [
            sys.executable,
            str(WORKSPACE / "tools" / "generate_bsl_semantic_parser.py"),
            "--grammar",
            str(COMBINED_GRAMMAR),
            "--output",
            str(rendered),
            "--write",
        ],
        check=True,
        cwd=WORKSPACE,
        env=environment,
    )

    assert rendered.read_bytes() == baseline.read_bytes()


@pytest.mark.skipif(
    not PARSERGEN_SRC,
    reason="ONEC_PARSERGEN_SRC is required for parsergen drift validation",
)
def test_check_renders_and_checks_the_current_combined_parser_target(
    tmp_path: Path,
) -> None:
    frozen = tmp_path / "generated_semantic_parser.py"
    environment = os.environ.copy()
    environment["ONEC_PARSERGEN_SRC"] = str(PARSERGEN_SRC)

    subprocess.run(
        [
            sys.executable,
            str(WORKSPACE / "tools" / "generate_bsl_semantic_parser.py"),
            "--output",
            str(frozen),
            "--write",
        ],
        check=True,
        cwd=WORKSPACE,
        env=environment,
    )
    subprocess.run(
        [
            sys.executable,
            str(WORKSPACE / "tools" / "generate_bsl_semantic_parser.py"),
            "--output",
            str(frozen),
            "--check",
        ],
        check=True,
        cwd=WORKSPACE,
        env=environment,
    )

    assert b'PARSERGEN_BACKEND_ID = "python-semantic-direct-v1"' in frozen.read_bytes()
    assert b"from onec_runtime.bsl.source.coordinates import SourceSpan" in frozen.read_bytes()


@pytest.fixture(scope="module")
def installed_parser_wheel(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    tmp_path = tmp_path_factory.mktemp("installed-parser-wheel")
    dist = tmp_path / "dist"
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(dist)],
        check=True,
        cwd=WORKSPACE,
    )
    wheel = next(dist.glob("*.whl"))
    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run(
        [str(python), "-m", "pip", "install", "--no-deps", str(wheel)],
        check=True,
    )
    return wheel, python


@pytest.mark.packaging
@pytest.mark.skipif(
    shutil.which("uv") is None or not COMMITTED_V2,
    reason="uv and the regenerated schema-2 artifact are required for wheel smoke",
)
def test_wheel_installs_and_compiles_without_repository_parser_inputs(
    tmp_path: Path,
    installed_parser_wheel: tuple[Path, Path],
) -> None:
    """Omitting the generated module or reintroducing parsergen breaks this smoke."""
    wheel, python = installed_parser_wheel
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        assert "onec_runtime/bsl/language/generated_semantic_parser.py" in names
        assert "onec_runtime/bsl/source/coordinates.py" in names
        assert "onec_runtime/bsl/source/mapping.py" in names
        assert "onec_runtime/bsl/source/artifacts.py" in names
        assert "onec_runtime/bsl/compilation/cell/compiler.py" in names
        assert "onec_runtime/bsl/source_coordinates.py" not in names
        assert "onec_runtime/bsl/generated_worker_semantic_parser.py" not in names
        for module in ("source_maps", "semantic_lowering", "notebook_cells", "notebook_methods", "notebook_method_globals", "module_delta", "worker_reload_source_map", "preprocessor"):
            assert f"onec_runtime/bsl/{module}.py" not in names

    subprocess.run(
        [
            str(python), "-I", "-c",
            "import sys; "
            "from onec_runtime.bsl.compilation.cell.compiler import BslCompiler; "
            "from onec_runtime.bsl.language.parser_target import PythonParserTarget, parse_raw_module; "
            "from onec_runtime.bsl.source.artifacts import SourceRef, SourceUnitKind, source_sha256; "
            "from onec_runtime.bsl.source.coordinates import Boundary, SourceSpan; "
            "from onec_runtime.bsl.source.mapping import SyntheticHit; "
            "text = 'X=F(); Функция F() Возврат 1; КонецФункции'; "
            "result=BslCompiler().compile(text,SourceRef(SourceUnitKind.NOTEBOOK_CELL,'synthetic',0,source_sha256(text))); "
            "assert result.body is not None and result.declarations[0].source is result.visible; "
            "method = result.declarations[0].executable; "
            "start = method.text.index(' Экспорт'); "
            "export = SourceSpan(start, start + len(' Экспорт')); "
            "anchor = Boundary(text.index(') Возврат') + 1, 'left'); "
            "hit = SyntheticHit(export, anchor); "
            "assert method.source_map.project(export).hits == (hit,); "
            "assert hit in method.source_map.candidates(anchor); "
            "module = '#Если Сервер Тогда\\r\\nПроцедура P() КонецПроцедуры\\r\\n#КонецЕсли'; "
            "root, tokens = parse_raw_module(module, PythonParserTarget.from_generated()); "
            "assert tokens[0].start == 0 and root.Elements.Items[0].span.start == module.index('Процедура'); "
            "assert 'onec_runtime.bsl.source_maps' not in sys.modules; "
            "assert 'onec_runtime.bsl.semantic_lowering' not in sys.modules; "
            "assert 'onec_runtime_build' not in sys.modules; "
            "assert 'parsergen' not in sys.modules and 'win32com' not in sys.modules",
        ],
        check=True,
        cwd=tmp_path,
    )


@pytest.mark.packaging
@pytest.mark.skipif(
    shutil.which("uv") is None or not Path(PARSERGEN_SRC).is_dir(),
    reason="uv and the parsergen source tree are required for the wheel build adapter smoke",
)
def test_installed_wheel_build_adapter_parses_generated_and_interpreted(
    tmp_path: Path,
    installed_parser_wheel: tuple[Path, Path],
) -> None:
    _, python = installed_parser_wheel
    script = """
from pathlib import Path
import sys

from onec_runtime.bsl.language.lexer import tokenize
from onec_runtime_build import parser_target_development

assert Path(parser_target_development.__file__).is_relative_to(sys.prefix)
assert "parsergen" not in sys.modules
development = parser_target_development.build_combined_development_target(
    Path(sys.argv[1]), Path(sys.argv[2])
)
tokens = tokenize("X=1;")
target = development.generated_target()
assert target.parse_tokens_ast(tokens, "Модуль").Elements.Items[0].Head.Head.Name == "X"
assert development.parse_tokens_interpreted(tokens, "Модуль").production == "Модуль"
development.recognize_tokens_interpreted(tokens, "Модуль")
assert development.validation_warnings == ()
assert target.manifest is development.manifest
"""
    completed = subprocess.run(
        [str(python), "-I", "-c", script, str(COMBINED_GRAMMAR), str(PARSERGEN_SRC)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
