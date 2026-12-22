"""One physical staging plan for one publication attempt."""
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID, uuid5

from onec_runtime.application.worker.ports import Evidence
from onec_runtime.errors import ProtocolError
from onec_runtime.worker_stage_protocol import (
    WorkerStageBatch,
    parse_worker_stage_batch_outcome,
    stage_worker_batch_instruction,
)

from .registrations import RegistrationStore


def invoke_once(invoke: Callable[[str], object], instruction: str) -> object:
    try:
        return invoke(instruction)
    except (Exception, KeyboardInterrupt):
        # A transport failure cannot establish whether the effect occurred.
        return None


@dataclass(frozen=True, slots=True, repr=False)
class StageAdapter:
    store: RegistrationStore
    invoke: Callable[[str], object]
    attempt_id: UUID
    batches: tuple[WorkerStageBatch, ...]

    @property
    def transaction_id(self) -> UUID:
        # The v2 wire envelope has a single UUID slot. Bind it to both identities.
        return uuid5(self.store.target_id, str(self.attempt_id))

    def stage_batch(self, batch: WorkerStageBatch) -> Evidence:
        instruction = stage_worker_batch_instruction(
            batch, batch_count=len(self.batches), transaction_id=self.transaction_id,
        )
        return self.decode(batch, invoke_once(self.invoke, instruction))

    def decode(self, batch: WorkerStageBatch, raw: object) -> Evidence:
        facts = None
        try:
            outcome = parse_worker_stage_batch_outcome(
                raw, batch, batch_count=len(self.batches), transaction_id=self.transaction_id,
            )
            self.store.record(outcome)
        except ProtocolError:
            status = "unknown"
        else:
            facts = outcome
            if outcome.failure is None:
                status = "confirmed"
            elif outcome.failure.outcome == "known_pre_swap":
                status = "rejected"
            else:
                status = "unknown"
        return Evidence(
            "stage_batch", self.attempt_id, self.store.target_id, status, facts, batch.batch_index,
        )
