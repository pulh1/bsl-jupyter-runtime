"""Bounded, exact replies to the four mutations of a target's root references."""
from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from onec_runtime.application.worker.ports import Evidence, PreparedRoot, TargetPlan
from onec_runtime.domain.worker.composition import WorkerComposition
from onec_runtime.domain.worker.generation import Registration, WorkerGeneration


@dataclass(frozen=True, slots=True, repr=False)
class Manifest:
    target_id: UUID
    generation: int
    manifest_id: str
    root_key: str
    composition: WorkerComposition
    registrations: tuple[Registration, ...]


@dataclass(frozen=True, slots=True, repr=False)
class Release:
    root: WorkerGeneration
    operation_id: UUID


@dataclass(frozen=True, slots=True, repr=False)
class CompilationFailure:
    registration_name: str


def prefix(
    action: str,
    root: Manifest | TargetPlan | WorkerGeneration,
    operation_id: UUID,
    previous_root: str,
) -> str:
    number = root.number if isinstance(root, WorkerGeneration) else root.generation
    return (
        f"onec-worker-root-v2|{action}|{root.target_id}|{operation_id}|{number}|"
        f"{root.manifest_id}|{previous_root}|{root.root_key}|"
    )


def decode(action: str, expected: PreparedRoot | Release, raw: object) -> Evidence:
    if isinstance(expected, Release):
        root = expected.root
        operation_id, previous = expected.operation_id, ""
        confirmation = root.root_key
    else:
        root = expected.plan
        operation_id, previous = root.attempt_id, root.previous_root
        confirmation = expected

    head = prefix(action, root, operation_id, previous)
    identity = (action, operation_id, root.target_id)
    if type(raw) is str and len(raw) <= len(head) + 128:
        if raw == head + "confirmed":
            return Evidence(*identity, "confirmed", confirmation)
        if raw == head + "rejected":
            return Evidence(*identity, "rejected")
        if action == "prepare_root" and isinstance(expected, PreparedRoot):
            for row in expected.registrations:
                if raw == head + "compile|" + row.registration_name:
                    return Evidence(*identity, "rejected", CompilationFailure(row.registration_name))
    return Evidence(*identity, "unknown")
