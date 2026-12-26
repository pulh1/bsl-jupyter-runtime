"""Target-lifetime EPF registrations, independent of generation retention."""
from __future__ import annotations

from hashlib import sha256
from typing import TYPE_CHECKING
from uuid import UUID

from onec_runtime.domain.worker.generation import Registration
from onec_runtime.errors import ProtocolError
from onec_runtime.worker_stage_protocol import (
    WorkerStageBatch,
    WorkerStageBatchOutcome,
    WorkerStageEntry,
    _temp_storage_session_id,
    build_worker_stage_batches,
)

if TYPE_CHECKING:
    from onec_runtime.application.worker.artifacts import PublicationArtifacts


def registration_name(logical_name: str, artifact_sha256: str) -> str:
    short = sha256(logical_name.casefold().encode("utf-8")).hexdigest()[:8]
    return f"OnecRuntime_{short}_{artifact_sha256[:16]}"


class RegistrationStore:
    def __init__(self, placement_id: UUID):
        self.placement_id = placement_id
        self._records: dict[str, Registration] = {}
        self._locators: dict[str, str] = {}
        self._orphans: set[str] = set()
        self._unusable: set[str] = set()
        self._session: str | None = None
        self._ended = False

    @property
    def orphan_urls(self) -> frozenset[str]:
        return frozenset(self._orphans)

    def require_active(self) -> None:
        if self._ended:
            raise ValueError("Worker target has ended")

    def missing(self, artifacts: PublicationArtifacts) -> tuple[WorkerStageBatch, ...]:
        self.require_active()
        entries = []
        for module in artifacts.modules:
            packed = module.packed
            name = registration_name(module.name, packed.sha256)
            record = self._records.get(name)
            if record is None:
                entries.append(WorkerStageEntry(module.name, packed.sha256, name, packed.payload))
            elif (record.name.casefold(), record.artifact_sha256) != (
                module.name.casefold(), packed.sha256,
            ):
                raise ValueError("Worker registration name collision")
            elif name in self._unusable:
                raise ValueError("Worker registration failed compilation")
        return build_worker_stage_batches(tuple(entries))

    def record(self, outcome: WorkerStageBatchOutcome) -> None:
        """Admit the correlated prefix atomically, including partial registrations."""
        self.require_active()
        records = tuple(
            Registration(name, row.registration_name, row.artifact_sha256, row.temp_storage_url)
            for name, row in zip(outcome.logical_names, outcome.connected, strict=True)
        )
        orphan = outcome.failure.orphan_url if outcome.failure else None
        urls = [row.temp_storage_url for row in records]
        if orphan:
            urls.append(orphan)
        sessions = {_temp_storage_session_id(url) for url in urls}
        if self._session is not None:
            sessions.add(self._session)
        if len(sessions) > 1:
            raise ProtocolError("Conflicting Worker storage session")
        for row in records:
            if (
                self._records.get(row.registration_name, row) != row
                or self._locators.get(row.temp_storage_url, row.registration_name)
                != row.registration_name
            ):
                raise ProtocolError("Conflicting Worker registration")
        if orphan in self._locators:
            raise ProtocolError("Conflicting Worker orphan locator")

        if sessions:
            self._session = sessions.pop()
        if orphan:
            self._orphans.add(orphan)
        for row in records:
            self._records[row.registration_name] = row
            self._locators[row.temp_storage_url] = row.registration_name
            self._orphans.discard(row.temp_storage_url)

    def confirmed(self, registration: str) -> Registration:
        return self._records[registration]

    def compilation_failed(self, registration: str) -> None:
        self._unusable.add(registration)

    def end_target(self, placement_id: UUID) -> None:
        if placement_id == self.placement_id:
            self._ended = True
            self._records.clear()
            self._locators.clear()
            self._orphans.clear()
            self._unusable.clear()
            self._session = None
