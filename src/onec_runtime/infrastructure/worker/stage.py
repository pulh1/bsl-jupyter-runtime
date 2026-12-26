"""One physical staging plan for one publication attempt."""
from dataclasses import dataclass
from uuid import UUID, uuid5

from onec_runtime.application.debugger.models import (
    Completed, EvalOptions, FrameAddress, NotSent, Rejected, Scalar,
)
from onec_runtime.application.debugger.ports import DebuggerPort
from onec_runtime.application.worker.ports import Evidence
from onec_runtime.errors import ProtocolError
from onec_runtime.worker_stage_protocol import (
    WorkerStageBatch,
    parse_worker_stage_batch_outcome,
    stage_worker_batch_instruction,
)

from .literals import bsl_string_literal
from .registrations import RegistrationStore


def service_expression(instruction: str) -> str:
    """Use the supplied service context without advancing its command loop."""
    code = bsl_string_literal(instruction + "\nРезультатИнструкции = Результат;")
    return f"RuntimeKernelServer.ВыполнитьКодВКонтекстеMain(e1cRuntimeКонтекст, {code})"


@dataclass(frozen=True, slots=True, repr=False)
class ServiceFrame:
    """Evaluate one receipt-bearing instruction on an already selected frame."""

    debugger: DebuggerPort
    frame: FrameAddress

    def evaluate(self, instruction: str, action: str, attempt: UUID,
                 index: int | None = None) -> Evidence | str:
        outcome = self.debugger.evaluate(self.frame, service_expression(instruction), EvalOptions())
        match outcome.result:
            case Completed(Scalar(value)):
                return value.value_string or value.presentation
            case NotSent():
                return Evidence(action, attempt, "not_sent", index=index)
            case Rejected():
                return Evidence(action, attempt, "rejected", index=index)
            case _:
                # A completed expression error can follow a successful write.
                return Evidence(action, attempt, "unknown", index=index)


@dataclass(frozen=True, slots=True, repr=False)
class StageAdapter:
    store: RegistrationStore
    service: ServiceFrame
    attempt_id: UUID
    batches: tuple[WorkerStageBatch, ...]

    @property
    def transaction_id(self) -> UUID:
        # The v2 wire envelope has a single UUID slot. Bind it to both identities.
        return uuid5(self.store.placement_id, str(self.attempt_id))

    def stage_batch(self, batch: WorkerStageBatch) -> Evidence:
        instruction = stage_worker_batch_instruction(
            batch, batch_count=len(self.batches), transaction_id=self.transaction_id,
        )
        self.store.require_active()
        raw = self.service.evaluate(instruction, "stage_batch", self.attempt_id, batch.batch_index)
        if isinstance(raw, Evidence):
            return raw
        try:
            outcome = parse_worker_stage_batch_outcome(
                raw, batch, batch_count=len(self.batches), transaction_id=self.transaction_id,
            )
            self.store.record(outcome)
        except ProtocolError:
            status = "unknown"
        else:
            if outcome.failure is None:
                status = "confirmed"
            elif outcome.failure.outcome == "known_pre_swap":
                status = "rejected"
            else:
                status = "unknown"
        return Evidence(
            "stage_batch", self.attempt_id, status, index=batch.batch_index,
        )
