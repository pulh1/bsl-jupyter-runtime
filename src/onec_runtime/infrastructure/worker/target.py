"""Publication on a single 1C target through a selected service frame."""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from hashlib import sha256
from uuid import UUID, uuid4

from onec_runtime.application.debugger.models import FrameAddress
from onec_runtime.application.debugger.ports import DebuggerPort
from onec_runtime.application.worker.artifacts import PublicationArtifacts
from onec_runtime.application.worker.ports import CompilationFailure, Evidence, PreparedRoot, TargetPlan
from onec_runtime.bsl.source.artifacts import OriginalSource
from onec_runtime.domain.worker.composition import WorkerComposition
from onec_runtime.domain.worker.generation import WorkerGeneration

from .receipts import Manifest, Release, decode
from .registrations import RegistrationStore, registration_name
from .roots import build_discard, build_prepare, build_release, build_swap
from .stage import ServiceFrame, StageAdapter


@dataclass(frozen=True, slots=True, repr=False)
class _Staging:
    composition: WorkerComposition
    names: tuple[tuple[str, str], ...]
    stage: StageAdapter


def _revision(source: OriginalSource) -> tuple[str, str, int, str]:
    ref = source.ref
    return ref.kind, ref.unit_id, ref.revision, ref.source_sha256


def _manifest_id(
    composition: WorkerComposition, artifacts: PublicationArtifacts,
    names: tuple[tuple[str, str], ...],
) -> str:
    # The byte key deliberately omits origin and revision. The publication cannot.
    document = {
        "artifacts": [
            (name, registration, module.packed.sha256)
            for (name, registration), module in zip(names, artifacts.modules, strict=True)
        ],
        "methods": [(method.name, _revision(method.source)) for method in composition.methods],
        "modules": [
            (module.origin, _revision(module.compiled.source)) for module in composition.modules
        ],
        "exports": composition.exports,
        "wiring": [(e.source, e.field, e.name, e.kind) for e in composition.wiring],
    }
    sealed = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(sealed.encode("utf-8")).hexdigest()


class TargetAdapter:
    """One command's access to the placement's persistent registrations."""

    def __init__(self, store: RegistrationStore, debugger: DebuggerPort, frame: FrameAddress):
        self._service = ServiceFrame(debugger, frame)
        self._store = store
        self._staging: dict[UUID, _Staging] = {}

    def plan(
        self, attempt_id: UUID, generation: int, previous_root: str,
        composition: WorkerComposition, artifacts: PublicationArtifacts,
    ) -> TargetPlan:
        batches = self._store.missing(artifacts)
        names = tuple(
            (m.name, registration_name(m.name, m.packed.sha256)) for m in artifacts.modules
        )
        plan = TargetPlan(
            attempt_id, generation, previous_root,
            f"generation-{generation}-{attempt_id.hex}", _manifest_id(composition, artifacts, names),
            len(batches),
        )
        stage = StageAdapter(self._store, self._service, attempt_id, batches)
        # The catalog admits only one attempt. Drop any purely local abandoned plan.
        self._staging = {attempt_id: _Staging(composition, names, stage)}
        return plan

    def stage_batch(self, plan: TargetPlan, index: int) -> Evidence:
        stage = self._staging[plan.attempt_id].stage
        return stage.stage_batch(stage.batches[index])

    def prepare_root(self, plan: TargetPlan) -> Evidence:
        staged = self._staging.pop(plan.attempt_id)
        registrations = tuple(
            replace(self._store.confirmed(registration), name=name)
            for name, registration in staged.names
        )
        manifest = Manifest(
            plan.generation, plan.manifest_id, plan.root_key,
            staged.composition, registrations,
        )
        return self._send(
            "prepare_root", PreparedRoot(plan, registrations),
            build_prepare(self._store.placement_id, manifest, plan.attempt_id, plan.previous_root),
        )

    def swap_root(self, prepared: PreparedRoot, retain_previous: bool) -> Evidence:
        instruction = build_swap(self._store.placement_id, prepared, retain_previous)
        return self._send("swap_root", prepared, instruction)

    def discard_root(self, prepared: PreparedRoot) -> Evidence:
        # Cleanup may be retried after a rejection under the same operation.
        dispatch = uuid4()
        instruction = build_discard(self._store.placement_id, prepared, dispatch)
        return self._send("discard_root", prepared, instruction, dispatch)

    def release_root(self, root: WorkerGeneration, operation_id: UUID) -> Evidence:
        dispatch = uuid4()
        instruction = build_release(self._store.placement_id, root, operation_id, dispatch)
        return self._send("release_root", Release(root, operation_id), instruction, dispatch)

    def _send(self, action: str, expected: PreparedRoot | Release, instruction: str,
              dispatch_id: UUID | None = None) -> Evidence:
        self._store.require_active()
        operation = expected.operation_id if isinstance(expected, Release) else expected.plan.attempt_id
        raw = self._service.evaluate(instruction, action, operation)
        if isinstance(raw, Evidence):
            return raw
        evidence = decode(self._store.placement_id, action, expected, raw, dispatch_id=dispatch_id)
        if isinstance(evidence.facts, CompilationFailure):
            self._store.compilation_failed(evidence.facts.registration_name)
        return evidence
