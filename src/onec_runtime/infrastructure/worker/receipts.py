"""Bounded, exact replies to the four mutations of a target's root references."""
from __future__ import annotations

from dataclasses import dataclass
from re import fullmatch
from uuid import UUID

from onec_runtime.application.worker.ports import CompilationFailure, Evidence, PreparedRoot, TargetPlan
from onec_runtime.domain.worker.composition import WorkerComposition
from onec_runtime.domain.worker.generation import Registration, WorkerGeneration


@dataclass(frozen=True, slots=True, repr=False)
class Manifest:
    generation: int
    manifest_id: str
    root_key: str
    composition: WorkerComposition
    registrations: tuple[Registration, ...]


@dataclass(frozen=True, slots=True, repr=False)
class Release:
    root: WorkerGeneration
    operation_id: UUID


def prefix(
    placement_id: UUID,
    action: str,
    root: Manifest | TargetPlan | WorkerGeneration,
    operation_id: UUID,
    previous_root: str,
    dispatch_id: UUID | None = None,
) -> str:
    number = root.number if isinstance(root, WorkerGeneration) else root.generation
    dispatch = f"{dispatch_id}|" if dispatch_id else ""
    return (
        f"onec-worker-root-v2|{action}|{placement_id}|{operation_id}|{number}|"
        f"{root.manifest_id}|{previous_root}|{root.root_key}|{dispatch}"
    )


def decode(placement_id: UUID, action: str, expected: PreparedRoot | Release, raw: object,
           *, dispatch_id: UUID | None = None) -> Evidence:
    if isinstance(expected, Release):
        root = expected.root
        operation_id, previous = expected.operation_id, ""
        confirmation = root.root_key
    else:
        root = expected.plan
        operation_id, previous = root.attempt_id, root.previous_root
        confirmation = expected

    head = prefix(placement_id, action, root, operation_id, previous, dispatch_id)
    identity = (action, operation_id)
    if type(raw) is str and len(raw) <= len(head) + 128:
        if raw == head + "confirmed":
            return Evidence(*identity, "confirmed", confirmation)
        if raw == head + "rejected":
            return Evidence(*identity, "rejected")
        if action == "prepare_root" and isinstance(expected, PreparedRoot):
            for row in expected.registrations:
                marker = head + "compile|" + row.registration_name
                if raw == marker or raw.startswith(marker + "|"):
                    location = fullmatch(
                        r"([1-9][0-9]{0,9}), *([1-9][0-9]{0,9})", raw[len(marker) + 1:]
                    )
                    line, column = map(int, location.groups()) if location else (None, None)
                    failure = CompilationFailure(row.name, row.registration_name, line, column)
                    return Evidence(*identity, "rejected", failure)
    return Evidence(*identity, "unknown")
