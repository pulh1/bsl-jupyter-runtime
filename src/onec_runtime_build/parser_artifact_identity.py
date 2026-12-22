"""Build-time provenance for generated parser artifacts."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from hashlib import sha256
import json
from pathlib import Path
import re
from types import CodeType, FunctionType
from typing import TypeAlias


ManifestOptionValue: TypeAlias = bool | int | str
ManifestOptions: TypeAlias = tuple[tuple[str, ManifestOptionValue], ...]
_SCHEMA_VERSION = 2
BSL_MANIFEST = Path("grammar/bsl-server-strict.manifest.json")


def parsergen_package_sha256(parsergen_source: Path) -> str:
    """Hash the normalized Python inputs for one parsergen package checkout."""
    package = parsergen_source / "parsergen"
    sources = sorted(
        (path for path in package.rglob("*.py") if path.is_file()),
        key=lambda path: path.as_posix(),
    )
    if not sources:
        raise ValueError("parsergen package must contain Python sources")
    digest = sha256()
    for source in sources:
        relative = source.relative_to(parsergen_source).as_posix().encode("utf-8")
        digest.update(relative)
        digest.update(b"\0")
        normalized = source.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        digest.update(normalized)
        digest.update(b"\0")
    return digest.hexdigest()


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _identity_sha256(payload: object) -> str:
    try:
        encoded = _canonical_json(payload).encode("utf-8")
    except TypeError as error:
        raise ValueError("parser artifact inputs must be JSON serializable") from error
    return sha256(encoded).hexdigest()


def _require_name(value: object, field: str) -> None:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")


def _require_sha256(value: object, field: str) -> None:
    if type(value) is not str or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError(f"{field} must be a lowercase hexadecimal SHA-256")


def _check_pairs(pairs: ManifestOptions, field: str) -> None:
    if type(pairs) is not tuple:
        raise ValueError(f"{field} must be a tuple of pairs")
    seen: set[str] = set()
    for pair in pairs:
        if type(pair) is not tuple or len(pair) != 2:
            raise ValueError(f"{field} requires key-value pairs")
        key, value = pair
        _require_name(key, field)
        if key in seen:
            raise ValueError(f"{field} keys must be unique")
        seen.add(key)
        if type(value) not in (bool, int, str):
            raise ValueError(f"{field} values must be booleans, integers or strings")


@dataclass(frozen=True, slots=True)
class ParserArtifactManifest:
    """Every consumer input that distinguishes one parser artifact from another."""

    schema_version: int
    backend_id: str
    artifact_role: str
    grammar_source_sha256: str
    parsergen_package_sha256: str | None
    entrypoints: tuple[tuple[str, str], ...]
    lookahead: int
    production_names: tuple[str, ...]
    optimizer_options: ManifestOptions
    codegen_options: ManifestOptions
    identity_sha256: str

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != _SCHEMA_VERSION:
            raise ValueError("unsupported parser artifact manifest schema")
        _require_name(self.backend_id, "backend_id")
        _require_name(self.artifact_role, "artifact_role")
        _require_sha256(self.grammar_source_sha256, "grammar_source_sha256")
        if self.parsergen_package_sha256 is not None:
            _require_sha256(self.parsergen_package_sha256, "parsergen_package_sha256")
        _require_sha256(self.identity_sha256, "identity_sha256")
        if type(self.lookahead) is not int or self.lookahead < 1:
            raise ValueError("lookahead must be a positive integer")
        if type(self.production_names) is not tuple or not self.production_names:
            raise ValueError("production_names must be a non-empty tuple")
        for name in self.production_names:
            _require_name(name, "production_names")
        productions = set(self.production_names)
        if len(productions) != len(self.production_names):
            raise ValueError("production_names must be unique")
        _check_pairs(self.entrypoints, "entrypoints")
        if not self.entrypoints:
            raise ValueError("entrypoints must not be empty")
        targets = set()
        for _, production in self.entrypoints:
            if production not in productions or production in targets:
                raise ValueError("entrypoints must target distinct known productions")
            targets.add(production)
        _check_pairs(self.optimizer_options, "optimizer_options")
        _check_pairs(self.codegen_options, "codegen_options")


def build_parser_artifact_manifest(
    *,
    backend_id: str,
    artifact_role: str,
    grammar_bytes: bytes,
    parsergen_package_sha256: str | None,
    entrypoints: tuple[tuple[str, str], ...],
    lookahead: int,
    production_names: tuple[str, ...],
    optimizer_options: ManifestOptions,
    codegen_options: ManifestOptions,
) -> ParserArtifactManifest:
    """Build an identity from raw inputs before any parsing normalization."""
    payload = {
        "schema_version": _SCHEMA_VERSION,
        "backend_id": backend_id,
        "artifact_role": artifact_role,
        "grammar_source_sha256": sha256(grammar_bytes).hexdigest(),
        "parsergen_package_sha256": parsergen_package_sha256,
        "entrypoints": entrypoints,
        "lookahead": lookahead,
        "production_names": production_names,
        "optimizer_options": optimizer_options,
        "codegen_options": codegen_options,
    }
    return ParserArtifactManifest(
        **payload,
        identity_sha256=_identity_sha256(payload),
    )


def _json_array(value: object, field: str) -> tuple:
    if type(value) is not list:
        raise ValueError(f"{field} must be a JSON array")
    return tuple(value)


def verify_parser_artifact_manifest(payload: object) -> ParserArtifactManifest:
    """Check the schema and the digest of the recorded inputs.

    The generator's --check compares the complete packaged code with a fresh build.
    """
    if type(payload) is not dict:
        raise ValueError("parser artifact manifest must be a JSON object")
    decoded = payload.copy()
    if decoded.get("schema_version") != _SCHEMA_VERSION:
        raise ValueError("unsupported parser artifact manifest schema")
    if decoded.keys() != {field.name for field in fields(ParserArtifactManifest)}:
        raise ValueError("missing or unknown parser artifact manifest fields")
    recorded_identity = decoded.pop("identity_sha256")
    if recorded_identity != _identity_sha256(decoded):
        raise ValueError("generated parser artifact identity is invalid")
    decoded["production_names"] = _json_array(decoded["production_names"], "production_names")
    for field in ("entrypoints", "optimizer_options", "codegen_options"):
        pairs = _json_array(decoded[field], field)
        decoded[field] = tuple(_json_array(item, field) for item in pairs)
    return ParserArtifactManifest(**decoded, identity_sha256=recorded_identity)


def parser_build_record(manifest: ParserArtifactManifest, generated_source: bytes) -> bytes:
    """Record the output digest separately from the identity of the generation inputs."""
    record = {
        "manifest": asdict(manifest),
        "generated_source_sha256": sha256(generated_source).hexdigest(),
    }
    return (_canonical_json(record) + "\n").encode("utf-8")


def _matches_loaded_parser(source: bytes, filename: str, parser: type) -> bool:
    """Detect a checkout change after import without executing the generated file again."""
    module = compile(source, filename, "exec", dont_inherit=True)
    for body in module.co_consts:
        if isinstance(body, CodeType) and body.co_name == parser.__name__:
            expected = {
                method.co_name: method for method in body.co_consts
                if isinstance(method, CodeType)
            }
            loaded = {
                name: method.__code__ for name, method in vars(parser).items()
                if isinstance(method, FunctionType)
            }
            return expected == loaded
    return False


def read_runtime_parser_manifest(repository: Path) -> ParserArtifactManifest:
    """Match the workspace build record to the parser used by offline tooling."""
    from onec_runtime.bsl.language import generated_semantic_parser as generated

    record = json.loads((repository / BSL_MANIFEST).read_text(encoding="utf-8"))
    if type(record) is not dict or record.keys() != {"manifest", "generated_source_sha256"}:
        raise ValueError("invalid parser build record")
    manifest = verify_parser_artifact_manifest(record["manifest"])
    source = Path(generated.__file__).read_bytes()
    if (
        record["generated_source_sha256"] != sha256(source).hexdigest()
        or manifest.grammar_source_sha256 != sha256(
            (repository / "grammar/bsl-server-strict.grammar").read_bytes()
        ).hexdigest()
        or manifest.entrypoints != generated.PARSER_ENTRYPOINTS
        or manifest.backend_id != generated.PARSERGEN_BACKEND_ID
        or manifest.artifact_role != "bsl-server-full"
        or not _matches_loaded_parser(source, generated.__file__, generated.GeneratedParser)
    ):
        raise ValueError("workspace manifest does not match the packaged parser")
    return manifest
