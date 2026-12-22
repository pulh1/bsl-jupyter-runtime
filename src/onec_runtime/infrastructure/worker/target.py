"""Publication on a single 1C target through the supplied instruction operation."""
from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial
from hashlib import sha256
from uuid import UUID, uuid4

from onec_runtime.application.worker.artifacts import PublicationArtifacts
from onec_runtime.application.worker.ports import CompilationFailure, Evidence, PreparedRoot, TargetPlan
from onec_runtime.bsl.source.artifacts import OriginalSource
from onec_runtime.domain.worker.composition import WorkerComposition
from onec_runtime.domain.worker.generation import WorkerGeneration

from .receipts import Manifest, Release, decode
from .registrations import RegistrationStore, registration_name
from .roots import build_discard, build_prepare, build_release, build_swap
from .stage import StageAdapter, invoke_once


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
    def __init__(
        self, target_id: UUID, invoke: Callable[[str], object],
        registrations: RegistrationStore | None = None,
    ):
        self.target_id = target_id
        self._invoke = invoke
        self._store = registrations or RegistrationStore(target_id)
        if self._store.target_id != target_id:
            raise ValueError("Registration store belongs to another target")
        self._staging: dict[UUID, _Staging] = {}
        self._pending: Callable[[object], Evidence] | None = None

    def plan(
        self, attempt_id: UUID, generation: int, previous_root: str,
        composition: WorkerComposition, artifacts: PublicationArtifacts,
    ) -> TargetPlan:
        batches = self._store.missing(artifacts)
        names = tuple(
            (m.name, registration_name(m.name, m.packed.sha256)) for m in artifacts.modules
        )
        plan = TargetPlan(
            attempt_id, self.target_id, generation, previous_root,
            f"generation-{generation}-{attempt_id.hex}", _manifest_id(composition, artifacts, names),
            len(batches),
        )
        stage = StageAdapter(self._store, self._invoke, attempt_id, batches)
        # The catalog admits only one attempt. Drop any purely local abandoned plan.
        self._staging = {attempt_id: _Staging(composition, names, stage)}
        return plan

    def stage_batch(self, plan: TargetPlan, index: int) -> Evidence:
        self._store.require_active()
        stage = self._staging[plan.attempt_id].stage
        batch = stage.batches[index]
        self._pending = partial(stage.decode, batch)
        return self._settle(stage.stage_batch(batch))

    def prepare_root(self, plan: TargetPlan) -> Evidence:
        staged = self._staging.pop(plan.attempt_id)
        registrations = tuple(
            replace(self._store.confirmed(registration), name=name)
            for name, registration in staged.names
        )
        manifest = Manifest(
            self.target_id, plan.generation, plan.manifest_id, plan.root_key,
            staged.composition, registrations,
        )
        return self._send(
            "prepare_root", PreparedRoot(plan, registrations),
            build_prepare(manifest, plan.attempt_id, plan.previous_root),
        )

    def swap_root(self, prepared: PreparedRoot, retain_previous: bool) -> Evidence:
        return self._send("swap_root", prepared, build_swap(prepared, retain_previous))

    def discard_root(self, prepared: PreparedRoot) -> Evidence:
        # Cleanup may be retried after a rejection under the same operation.
        dispatch = uuid4()
        return self._send("discard_root", prepared, build_discard(prepared, dispatch), dispatch)

    def release_root(self, root: WorkerGeneration, operation_id: UUID) -> Evidence:
        dispatch = uuid4()
        return self._send(
            "release_root", Release(root, operation_id), build_release(root, operation_id, dispatch),
            dispatch,
        )

    def _send(self, action: str, expected: PreparedRoot | Release, instruction: str,
              dispatch_id: UUID | None = None) -> Evidence:
        self._store.require_active()
        self._pending = partial(decode, action, expected, dispatch_id=dispatch_id)
        return self.receive(invoke_once(self._invoke, instruction))

    def receive(self, raw: object) -> Evidence:
        """Decode a late reply using exactly the same request, without another invocation."""
        self._store.require_active()
        if self._pending is None:
            raise ValueError("No outstanding Worker instruction")
        return self._settle(self._pending(raw))

    def _settle(self, evidence: Evidence) -> Evidence:
        if evidence.outcome != "unknown":
            self._pending = None
        if evidence.outcome == "rejected":
            self._staging.pop(evidence.attempt_id, None)
            if isinstance(evidence.facts, CompilationFailure):
                self._store.compilation_failed(evidence.facts.registration_name)
        return evidence

    def end_target(self, target_id: UUID) -> None:
        if target_id == self.target_id:
            self._store.end_target(target_id)
            self._pending = None
            self._staging.clear()
