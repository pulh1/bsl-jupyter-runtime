"""Route public MAIN and CAPTURE operations while one arbiter owns RDBG."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from threading import RLock, Thread
from typing import Callable
from uuid import uuid4
from weakref import WeakKeyDictionary

from onec_runtime.capture import (
    build_live_capture_root_transfer_call, build_live_current_capture_call,
)
from onec_runtime.capture_evaluation import (
    CaptureEvaluationKind, CaptureFailureDiagnostic, CapturePhase,
)
from onec_runtime.capture_values import VariableRole
from onec_runtime.bsl.diagnostics import WorkerDiagnosticArtifact
from onec_runtime.bsl.language.parser_target import PythonParserTarget
from onec_runtime.errors import BslExecutionError, ProtocolError, StaleCaptureError
from onec_runtime.execution.arbiter import (
    CancelledBeforeEffect,
    ConfirmedFailure,
    ExecutionTicket,
    OutcomeUnknown,
    Plan,
    RdbgArbiter,
    ReadyForPolicy,
    RouteToken,
    SessionPort,
    Settlement,
    StaleRoute,
    StopRequestOutcome,
)
from onec_runtime.execution.capture.adapter import CaptureSetupAdapter
from onec_runtime.execution.capture.cell_evaluator import CaptureCellEvaluator
from onec_runtime.execution.capture.evaluation_ledger import CaptureEvaluationLedger
from onec_runtime.execution.capture.executor import CaptureExecutor
from onec_runtime.execution.capture.inspection import CaptureInspectionExecutor
from onec_runtime.execution.capture.manager_metadata import (
    CaptureManagerMetadataPlan, CaptureManagerProbePlan, CaptureTableSchemaPlan,
    CaptureSelectedTableDescriptor, CaptureSelectedTableSchemaPlan,
)
from onec_runtime.execution.capture.materialization import CaptureMaterializationPlan
from onec_runtime.execution.capture.selected_table_materialization import (
    CaptureSelectedTableTransferRequest,
)
from onec_runtime.execution.capture.messages import CaptureMessageCollector
from onec_runtime.execution.capture.operation_executor import (
    CaptureCellOperation, CaptureOperationRepairRequired,
    CaptureCellOperationExecutor,
)
from onec_runtime.execution.capture.policy import CaptureCellPolicy, CapturePreparedPayload
from onec_runtime.execution.capture.scope import (
    CaptureContextState, CaptureFrameIdentity, CaptureScope,
)
from onec_runtime.execution.capture.writeback import (
    CaptureWritebackExecutor, RootWritePhase, WritebackDisposition,
)
from onec_runtime.execution.breakpoint_routes import RouteBreakpointWorkspace
from onec_runtime.execution.contracts import (
    Accepted, Current, PreparationContext, PreparedCell, Rejected,
    StalePreparation, StalePreparedDispatch, SubmissionReceipt, Unavailable,
)
from onec_runtime.execution.completion_fields import CompletionFieldsPlan
from onec_runtime.execution.continuation_models import (
    ContinuationAttemptEvidence, ContinuationAttemptSpec,
)
from onec_runtime.execution.controller.capture_data_plane import (
    submit_typed_variable_page as submit_capture_typed_page_plan,
    submit_variable as submit_capture_variable_plan,
    submit_variable_page as submit_capture_page_plan,
)
from onec_runtime.execution.controller.capture_private_data_plane import (
    CapturePrivateDataPlane,
)
from onec_runtime.execution.controller.stop_coordinator import (
    StopContext, StopCoordinator, TargetExitProof,
)
from onec_runtime.execution.evaluation import (
    EvaluationSuspended, wait_for_pending_result,
)
from onec_runtime.execution.main import MainExecutor, MainOperation, MainPhase
from onec_runtime.execution.main.completion import MainRemoteCompletion, read_main_completion
from onec_runtime.execution.main.idle_materialization import MainIdleTargetFence
from onec_runtime.execution.main.policy import MainCellPolicy, MainPreparedPayload
from onec_runtime.execution.preparation import WorkerCandidateIntent
from onec_runtime.execution.snapshot_binding import (
    RoutePreparationSnapshot, RouteSnapshotGuard, SnapshotRouteBinding,
)
from onec_runtime.execution.termination import (
    FileTerminationConfirmed, ServerTerminationConfirmed,
)
from onec_runtime.execution.worker import (
    WorkerActivationLease, WorkerActivationPort, WorkerActivationUnknown,
    WorkerArtifactPrebuildPort,
)
from onec_runtime.execution.worker_activation import PrebuiltWorkerIntent
from onec_runtime.rdbg.models import EvaluationResult, ModuleLocation, StopEvent, TargetId
from onec_runtime.runtime_models import CaptureCorrelationTicket, OperationState
from onec_runtime.stop_routing import BreakpointRegistry, StopReason, classify_stop


class MainYieldKind(str, Enum):
    CAPTURE = "capture"
    COMPLETED = "completed"
    DEBUG_STOP = "debug_stop"


@dataclass(frozen=True, slots=True)
class MainYield:
    kind: MainYieldKind
    operation: MainOperation = field(repr=False)
    scope: CaptureScope | None = field(default=None, repr=False)
    completion: MainRemoteCompletion | None = field(default=None, repr=False)
    stop: StopEvent | None = field(default=None, repr=False)
    pinned_manifest_sha256: str | None = field(default=None, repr=False)
    pinned_artifacts: tuple[WorkerDiagnosticArtifact, ...] = field(
        default=(), repr=False,
    )


@dataclass(frozen=True, slots=True)
class _PreparationRecord:
    context: PreparationContext
    route: RouteToken
    revision: int
    snapshot: RoutePreparationSnapshot
    owner: MainOperation | CaptureScope | None
    snapshot_reader: Callable[[], RoutePreparationSnapshot] = field(repr=False)


@dataclass(slots=True)
class _CaptureWorkerLeaseSlot:
    lease: WorkerActivationLease | None = field(default=None, init=False)


@dataclass(frozen=True, slots=True)
class _CaptureCellRepair:
    operation: CaptureCellOperation
    scope: CaptureScope
    result_policy: Callable[[object], object]
    policy_bound: bool
    ledger: CaptureEvaluationLedger
    receipt_id: str
    worker_lease: _CaptureWorkerLeaseSlot


class _ContinuationAdmission:
    """Local successor plan for the exact paused scope; no RDBG side effect."""

    def __init__(
        self, controller: ExecutionController, scope: CaptureScope,
        operation: MainOperation, route: RouteToken,
        spec: ContinuationAttemptSpec,
        locations: tuple[ModuleLocation, ...],
        ticket: CaptureCorrelationTicket | None,
        original_registry: BreakpointRegistry,
    ) -> None:
        self._controller = controller
        self.scope = scope
        self.operation = operation
        self.route = route
        self.spec = spec
        self.locations = locations
        self.ticket = ticket
        self.original_registry = original_registry
        self.consumed = False
        self.closed = False
        self.continue_state = "unattempted"
        self.frozen_root_statuses: tuple[tuple[str, str], ...] | None = None
        self.resume_ticket: ExecutionTicket | None = None

    def commit(self) -> None:
        with self._controller._lock:
            if (
                self.closed
                or not self.consumed
                or self.continue_state != "acknowledged"
                or self._controller._continuation_admission is not self
                or self.resume_ticket is None
                or not self.resume_ticket.status().settled
            ):
                raise ProtocolError("Continuation has no confirmed result to commit")
            try:
                self.resume_ticket.wait_settled(0)
            except BaseException:
                raise ProtocolError(
                    "Continuation has no confirmed result to commit"
                ) from None
            self.frozen_root_statuses = (
                self._controller.continuation_attempt_evidence(
                    self.spec.attempt_id,
                ).root_statuses
            )
            self._controller._continuation_admission = None
            self.closed = True

    def rollback(self) -> None:
        self._controller._rollback_continuation_admission(self)

    def quarantine(self) -> None:
        # Unknown remote effects must not be retried or undone by assumption.
        # Frame identity and resource debts remain with the controller.
        with self._controller._lock:
            if self.closed:
                return
            if self._controller._continuation_admission is self:
                self._controller._continuation_admission = None
            self.closed = True


class _RawSettlementServices:
    """Keep component callers' raw outcomes until runtime services are bound."""

    def settle_main(self, outcome: object, _payload: MainPreparedPayload) -> object:
        return outcome

    def settle_capture(self, outcome: object, _payload: CapturePreparedPayload) -> object:
        return outcome


class ExecutionController:
    """Choose the current route; executors own protocol command sequences."""

    def _submit_direct_ticket(
        self,
        route: RouteToken,
        plan: Plan,
        *,
        finalizer: Callable[[object], object] | None = None,
        on_admitted: Callable[[ExecutionTicket], None] | None = None,
        on_pre_effect_cancel: Callable[[], None] | None = None,
    ) -> ExecutionTicket:
        """Publish a direct ticket before dispatch and retain it on interruption."""

        receipt = SubmissionReceipt()
        try:
            ticket = self._arbiter.submit(
                route, plan, finalizer=finalizer, receipt=receipt,
            )
            if on_admitted is not None:
                on_admitted(ticket)
            self._arbiter.dispatch(ticket)
            return ticket
        except BaseException:
            # submit() can return from arbiter admission and still be
            # interrupted before its caller receives the ticket. The receipt
            # is adopted under the same mailbox lock as queue insertion.
            ticket = receipt.ticket
            if ticket is None:
                if on_pre_effect_cancel is not None:
                    on_pre_effect_cancel()
            else:
                outcome = self.request_stop(ticket)
                cancelled = outcome is StopRequestOutcome.CANCELLED_BEFORE_EFFECT
                if outcome is StopRequestOutcome.ALREADY_SETTLED:
                    try:
                        ticket.wait_settled(0)
                    except CancelledBeforeEffect:
                        cancelled = True
                    except BaseException:
                        pass
                if cancelled and on_pre_effect_cancel is not None:
                    on_pre_effect_cancel()
            raise

    def bind_worker_activation(self, activation: WorkerActivationPort) -> None:
        """Install the one Worker activation port before route preparation.

        Binding changes the Worker snapshot authority used by subsequent
        preparation, so it is only valid before a MAIN operation or local
        preparation has become live.
        """

        if (
            activation is None
            or not callable(getattr(activation, "pin_active", None))
            or not callable(getattr(activation, "activate", None))
        ):
            raise TypeError("Worker activation port is required")
        with self._lock:
            if self._worker_activation is not None:
                raise ProtocolError("Worker activation is already bound")
            operation = self.main_operation
            if operation is not None and not operation.terminal:
                raise ProtocolError("Worker activation cannot bind during MAIN")
            if self.capture_scope is not None or self._capture_route is not None:
                raise ProtocolError("Worker activation requires an idle controller route")
            if self._preparations:
                raise ProtocolError("Worker activation cannot bind with outstanding preparation")
            if self._main_worker_activation_pending() or self._arbiter.has_pending_operations:
                raise ProtocolError("Worker activation requires an idle RDBG arbiter")
            self._worker_activation = activation

    def main_idle_fence(self) -> MainIdleTargetFence | None:
        """Return the current MAIN-idle route and target only while confirmed idle."""

        with self._lock:
            snapshot = self._value_route_snapshot_locked()
            return snapshot if isinstance(snapshot, MainIdleTargetFence) else None

    def main_idle_fence_in_ticket(self) -> MainIdleTargetFence | None:
        """Recheck the idle target within its already admitted arbiter ticket."""

        with self._lock:
            snapshot = self._value_route_snapshot_locked(allow_pending=True)
            return snapshot if isinstance(snapshot, MainIdleTargetFence) else None

    def value_route_snapshot(self) -> CaptureScope | MainIdleTargetFence | None:
        """Copy the one route currently safe for value work without RDBG I/O."""

        with self._lock:
            return self._value_route_snapshot_locked()

    def _value_route_snapshot_locked(
        self, *, allow_pending: bool = False,
    ) -> CaptureScope | MainIdleTargetFence | None:
        if self._confirmed_target_termination is not None:
            return None
        if self._arbiter.has_pending_operations and not allow_pending:
            return None
        route = self._arbiter.current_route
        operation = self.main_operation
        scope = self.capture_scope
        if (
            operation is not None
            and operation.phase is MainPhase.SUSPENDED_CAPTURE
            and scope is not None
            and scope.context_state is CaptureContextState.READY
            and scope.frame_identity is CaptureFrameIdentity.CONFIRMED
            and self._capture_route == route
        ):
            return scope
        if (
            scope is not None
            or route.context_id != "main"
            or (operation is not None and not operation.terminal)
        ):
            return None
        target = (
            operation.target
            if operation is not None and operation.target is not None
            else self._initial_target_id
        )
        return None if target is None else MainIdleTargetFence(route, target)

    def worker_mutation_route(self):
        """Identify the stopped route for a helper inside an admitted ticket."""

        from onec_runtime.execution.worker_mutation import (
            CapturePausedWorkerRoute, MainPausedWorkerRoute,
        )

        with self._lock:
            if self._confirmed_target_termination is not None:
                raise ProtocolError("The target was terminated")
            if self._continuation_admission is not None:
                raise ProtocolError(
                    "Worker mutation is blocked by a continuation admission"
                )
            operation = self.main_operation
            scope = self.capture_scope
            if (
                operation is not None
                and operation.phase is MainPhase.SUSPENDED_CAPTURE
                and scope is not None
                and scope.context_state is CaptureContextState.READY
                and scope.frame_identity is CaptureFrameIdentity.CONFIRMED
                and self._capture_route == self._arbiter.current_route
            ):
                return CapturePausedWorkerRoute(operation, scope)
            if scope is None and (operation is None or operation.terminal):
                if self._planned_capture_ticket is not None:
                    raise ProtocolError(
                        "Worker MAIN helper cannot overtake an armed CAPTURE ticket"
                    )
                route = self._arbiter.current_route
                if route.context_id != "main":
                    raise ProtocolError("Worker MAIN helper requires the MAIN route")
                target_id = (
                    operation.target
                    if operation is not None and operation.target is not None
                    else self._initial_target_id
                )
                if target_id is not None:
                    return MainPausedWorkerRoute(target_id, operation, route)
            raise ProtocolError("Worker mutation has no confirmed stopped route")

    def capture_evaluation_ledger(self) -> CaptureEvaluationLedger:
        """Return the local public-evaluation ledger for the ready CAPTURE stop."""

        with self._lock:
            scope = self.capture_scope
            ledger = self._capture_evaluation_ledger
            if (
                scope is None
                or ledger is None
                or not self._capture_view_scope_is_current(scope)
            ):
                raise ProtocolError("No ready CAPTURE evaluation ledger is available")
            return ledger

    def invalidate_capture_inspection(self) -> None:
        """Revoke saved frame handles while retaining the stopped MAIN route.

        A caller can lose confidence in its source or inspection preparation
        without proving that the debugger frame was released. The scope keeps
        its execution lifecycle; all existing frame and value handles fail
        their inspection fence after this local revocation.
        """

        with self._lock:
            scope = self.capture_scope
            if scope is None or not self._capture_view_scope_is_current(scope):
                raise ProtocolError("No ready CAPTURE inspection is available")
            scope.invalidate_inspection()

    def _capture_view_scope_is_current(self, expected: CaptureScope) -> bool:
        # Ledger waits hold their own condition.  This predicate must not
        # acquire the controller lock, because admission can call the ledger
        # while holding that lock.  Identity reads are local evidence only;
        # the controller still validates its route under lock before dispatch.
        return (
            self.capture_scope is expected
            and expected.context_state is CaptureContextState.READY
            and expected.frame_identity is CaptureFrameIdentity.CONFIRMED
            and self._capture_route == self._arbiter.current_route
        )

    def status_facts(self):
        """Copy local operation and stop evidence for public status projection.

        This read does not send RDBG or infer loss from a pending wait. Ticket
        phase belongs to the activity selected under this controller lock.
        """

        from onec_runtime.execution.status_projection import (
            ControllerStatusFacts, ExecutionActivity,
        )

        with self._lock:
            operation = self.main_operation
            scope = self.capture_scope
            active = self._arbiter.active_ticket
            ticket = active
            activity = ExecutionActivity.NONE
            if ticket is self._resume_ticket and ticket is not None:
                activity = ExecutionActivity.CAPTURE_RESUME
            elif ticket is self._worker_activation_main_ticket and ticket is not None:
                activity = ExecutionActivity.MAIN
            elif ticket is self._main_stop_ticket and ticket is not None:
                activity = (
                    ExecutionActivity.DEBUG_RESUME
                    if operation is not None
                    and operation.phase is MainPhase.SUSPENDED_USER
                    else ExecutionActivity.MAIN
                )
            elif ticket is not None and ticket in self._capture_cell_operations:
                activity = ExecutionActivity.CAPTURE
            elif ticket is not None:
                activity = ExecutionActivity.MAINTENANCE
            if ticket is None:
                for candidate, kind in (
                    (self._resume_ticket, ExecutionActivity.CAPTURE_RESUME),
                    (self._worker_activation_main_ticket, ExecutionActivity.MAIN),
                    (self._main_stop_ticket, ExecutionActivity.MAIN),
                ):
                    if candidate is not None and not candidate.status().settled:
                        ticket = candidate
                        activity = kind
                        break
            if ticket is None:
                for candidate in self._capture_cell_operations:
                    if not candidate.status().settled:
                        ticket = candidate
                        activity = ExecutionActivity.CAPTURE
                        break
            ticket_phase = None if ticket is None else ticket.status().phase
            if ticket_phase == "settled":
                activity = ExecutionActivity.NONE
            main_succeeded = None
            if operation is not None and operation.phase is MainPhase.COMPLETED:
                completion = operation.completion
                if isinstance(completion, MainRemoteCompletion):
                    main_succeeded = not completion.error
                elif ticket_phase != "unknown":
                    main_succeeded = False
            return ControllerStatusFacts(
                runtime_generation=self._generation,
                command_id=(
                    self._command_sequence if operation is None
                    else operation.command_id
                ),
                main_phase=(
                    MainPhase.LOST if self._confirmed_target_termination is not None
                    else None if operation is None else operation.phase
                ),
                capture_context_state=(
                    None if scope is None else scope.context_state
                ),
                capture_frame_identity=(
                    None if scope is None else scope.frame_identity
                ),
                capture_setup=(
                    None if scope is None else scope.setup_snapshot()
                ),
                activity=activity,
                ticket_phase=ticket_phase,
                main_succeeded=main_succeeded,
            )

    def configure_capture_points(
        self, locations: tuple[ModuleLocation, ...],
    ) -> None:
        """Replace idle capture locations for the next MAIN dispatch.

        The next MAIN command installs the full workspace through its owned
        arbiter port. Reconfiguring a suspended or running command requires a
        separate workspace transaction and is refused here.
        """

        if type(locations) is not tuple or any(
            not isinstance(location, ModuleLocation) for location in locations
        ):
            raise TypeError("capture locations must be an immutable location tuple")
        with self._lock:
            operation = self.main_operation
            if operation is not None and not operation.terminal:
                raise ProtocolError("capture points cannot change during MAIN")
            if self._main_worker_activation_pending() or self._arbiter.has_pending_operations:
                raise ProtocolError("RDBG activity prevents capture point changes")
            routes = self._breakpoint_routes
            self._registry = (
                routes.plan_idle_captures(self._registry, locations)
                if routes is not None
                else BreakpointRegistry(
                    self._registry.service, locations, self._registry.users,
                )
            )
            self._planned_capture_ticket = None
            self._preparation_revision += 1

    def configure_continuation_capture_points(
        self, locations: tuple[ModuleLocation, ...],
    ) -> None:
        """Replace points on a confirmed paused scope through one arbiter ticket."""

        if type(locations) is not tuple or any(
            type(location) is not ModuleLocation for location in locations
        ) or len(set(locations)) != len(locations):
            raise TypeError("continuation capture locations are invalid")
        with self._lock:
            scope = self.capture_scope
            operation = self.main_operation
            route = self._capture_route
            ledger = self._capture_evaluation_ledger
            routes = self._breakpoint_routes
            if (
                scope is None
                or scope.context_state is not CaptureContextState.READY
                or scope.frame_identity is not CaptureFrameIdentity.CONFIRMED
                or operation is None
                or operation.phase is not MainPhase.SUSPENDED_CAPTURE
                or route is None
                or route != self._arbiter.current_route
                or ledger is None
                or ledger.status().phase is not CapturePhase.PAUSED
                or self._continuation_admission is not None
                or self._resume_in_flight()
                or self._arbiter.has_pending_operations
                or routes is None
            ):
                raise ProtocolError("Continuation points require an idle CAPTURE stop")
            original_registry = self._registry

            def plan(port: SessionPort) -> Settlement:
                routes.rearm_captured_successor(
                    original_registry, locations, port=port,
                )
                with self._lock:
                    if (
                        self.capture_scope is not scope
                        or self.main_operation is not operation
                        or self._capture_route != route
                    ):
                        raise ProtocolError("CAPTURE route changed during point rearm")
                    self._registry = BreakpointRegistry(
                        original_registry.service, locations,
                        original_registry.users,
                    )
                    self._preparation_revision += 1
                return Settlement(None)

            ticket = self._submit_direct_ticket(route, plan)
        while not ticket.status().settled:
            if ticket.wait_unknown(timeout=1.0):
                raise ProtocolError("CAPTURE point rearm outcome is unknown")
        ticket.wait_settled(0)

    def prepare_capture_ticket(self) -> CaptureCorrelationTicket:
        """Bind an opaque capture intent to the next MAIN command and stop."""

        with self._lock:
            operation = self.main_operation
            if operation is not None and not operation.terminal:
                scope = self.capture_scope
                ledger = self._capture_evaluation_ledger
                if (
                    operation.phase is not MainPhase.SUSPENDED_CAPTURE
                    or scope is None
                    or scope.context_state is not CaptureContextState.READY
                    or scope.frame_identity is not CaptureFrameIdentity.CONFIRMED
                    or self._capture_route != self._arbiter.current_route
                    or ledger is None
                    or ledger.status().phase is not CapturePhase.PAUSED
                    or self._continuation_admission is not None
                    or self._resume_in_flight()
                    or self._arbiter.has_pending_operations
                    or not self._registry.captures
                ):
                    raise ProtocolError("Capture ticket requires a paused CAPTURE route")
                settlement = self._route_settlement_service()
                if settlement is None:
                    raise ProtocolError("MAIN publication is unavailable")
                ticket = CaptureCorrelationTicket(
                    ticket_id=f"capture_{uuid4().hex}",
                    expected_operation_id=operation.command_id,
                    expected_stop_sequence=(
                        settlement.next_capture_stop_sequence(operation)
                    ),
                )
                settlement.rebind_next_capture_ticket(operation, ticket)
                return ticket
            if self._main_worker_activation_pending() or self._arbiter.has_pending_operations:
                raise ProtocolError("RDBG activity prevents capture ticket preparation")
            if not self._registry.captures:
                raise ProtocolError("Capture ticket requires armed capture points")
            ticket = CaptureCorrelationTicket(
                ticket_id=f"capture_{uuid4().hex}",
                expected_operation_id=self._command_sequence + 1,
                expected_stop_sequence=1,
            )
            self._planned_capture_ticket = ticket
            return ticket

    def _install_main_workspace(self, port: SessionPort) -> None:
        routes = self._breakpoint_routes
        if routes is None:
            port.set_breakpoints(self._registry.full_locations)
        else:
            routes.install_main(self._registry, port=port)

    def _shield_capture_workspace(self, port: SessionPort) -> None:
        routes = self._breakpoint_routes
        if routes is None:
            port.set_breakpoints(self._registry.evaluation_locations)
        else:
            routes.shield_capture(port=port)

    def _restore_capture_workspace(self, port: SessionPort) -> None:
        routes = self._breakpoint_routes
        if routes is None:
            port.set_breakpoints(self._registry.full_locations)
        else:
            routes.restore_capture(port=port)

    def __init__(
        self,
        arbiter: RdbgArbiter,
        main_executor: MainExecutor,
        capture_executor: CaptureExecutor,
        capture_cell_evaluator: CaptureCellEvaluator,
        registry: BreakpointRegistry,
        *,
        runtime_generation: int,
        parser_target: PythonParserTarget | None = None,
        snapshot_provider: Callable[[], RoutePreparationSnapshot] | None = None,
        capture_snapshot_provider: (
            Callable[[MainOperation], RoutePreparationSnapshot] | None
        ) = None,
        settlement_services: object | None = None,
        worker_activation: WorkerActivationPort | None = None,
        message_collector: CaptureMessageCollector | None = None,
        breakpoint_routes: RouteBreakpointWorkspace | None = None,
        initial_target_id: TargetId | None = None,
    ) -> None:
        if type(runtime_generation) is not int or runtime_generation <= 0:
            raise ValueError("runtime_generation must be positive")
        if initial_target_id is not None and not isinstance(initial_target_id, TargetId):
            raise TypeError("initial target identity is invalid")
        self._arbiter = arbiter
        self._main_executor = main_executor
        self._capture_executor = capture_executor
        self._capture_cell_executor = CaptureCellOperationExecutor(
            capture_cell_evaluator, message_collector=message_collector,
        )
        self._capture_message_collector = message_collector
        self._capture_inspection_executor = CaptureInspectionExecutor()
        self._capture_writeback_executor = CaptureWritebackExecutor()
        self._registry = registry
        self._breakpoint_routes = breakpoint_routes
        self._capture_private_data_plane = CapturePrivateDataPlane(
            shield_workspace=self._shield_capture_workspace,
            restore_workspace=self._restore_capture_workspace,
        )
        self._generation = runtime_generation
        self._initial_target_id = initial_target_id
        self._parser_target = parser_target
        self._snapshot_provider = snapshot_provider
        self._capture_snapshot_provider = capture_snapshot_provider
        self._settlement_services = (
            settlement_services if settlement_services is not None else _RawSettlementServices()
        )
        self._worker_activation = worker_activation
        self._lock = RLock()
        self._command_sequence = 0
        self._stop_sequence = 0
        self._planned_capture_ticket: CaptureCorrelationTicket | None = None
        self._continuation_admission: _ContinuationAdmission | None = None
        self._continuation_attempts: dict[str, _ContinuationAdmission] = {}
        self.main_operation: MainOperation | None = None
        self.capture_scope: CaptureScope | None = None
        self._capture_evaluation_ledger: CaptureEvaluationLedger | None = None
        self._capture_route: RouteToken | None = None
        self._resume_ticket: ExecutionTicket | None = None
        self._main_stop_ticket: ExecutionTicket | None = None
        self._worker_activation_main_ticket: ExecutionTicket | None = None
        self._main_worker_leases: dict[int, WorkerActivationLease] = {}
        self._preparation_revision = 0
        self._preparations: dict[object, _PreparationRecord] = {}
        self._capture_cell_operations: WeakKeyDictionary[
            ExecutionTicket, _CaptureCellRepair
        ] = WeakKeyDictionary()
        self._main_dispatch_operations: WeakKeyDictionary[
            ExecutionTicket, MainOperation | None
        ] = WeakKeyDictionary()
        self._confirmed_target_termination: (
            FileTerminationConfirmed | ServerTerminationConfirmed | None
        ) = None
        self._stop_coordinator = StopCoordinator(
            arbiter,
            snapshot=self._stop_context,
            cancelled_before_effect=self._stop_cancelled_before_effect,
            confirmed_exit=self._stop_confirmed_exit,
        )

    @property
    def confirmed_target_termination(
        self,
    ) -> FileTerminationConfirmed | ServerTerminationConfirmed | None:
        """Return exact target-exit proof observed from an owned Stop ticket."""

        with self._lock:
            return self._confirmed_target_termination

    def await_preparation_context(self) -> PreparationContext | Unavailable:
        """Select one stable statement route without reserving RDBG for lowering.

        A MAIN command's stop ticket is observed outside the controller lock.
        Its initiating notebook waiter may detach without cancelling this wait.
        """

        parser_target = self._parser_target
        provider = self._snapshot_provider
        if parser_target is None or provider is None:
            return Unavailable("Statement preparation is not configured")
        while True:
            with self._lock:
                if self._confirmed_target_termination is not None:
                    return Unavailable("The target was terminated")
                stop_ticket = self._main_stop_ticket
                if stop_ticket is not None and stop_ticket.status().settled:
                    self._main_stop_ticket = None
                    stop_ticket = None
            if stop_ticket is not None:
                try:
                    stop_ticket.wait_settled()
                except Exception:
                    # A settled MAIN error still needs route classification.
                    pass
                continue

            if self._arbiter.wait_for_idle_heartbeat():
                continue

            # A value reply may settle before its private-key cleanup ticket.
            # That ticket still owns RDBG, but it is part of the completed
            # operation, so the next statement waits for it outside our lock.
            if self._arbiter.wait_for_dependent_cleanup():
                continue

            with self._lock:
                operation_before = self.main_operation
                scope_before = self.capture_scope
                capture_reader = self._capture_snapshot_provider
                capture_before = (
                    capture_reader is not None
                    and operation_before is not None
                    and operation_before.phase is MainPhase.SUSPENDED_CAPTURE
                    and scope_before is not None
                    and scope_before.context_state is CaptureContextState.READY
                    and scope_before.frame_identity is CaptureFrameIdentity.CONFIRMED
                )
            snapshot_reader: Callable[[], RoutePreparationSnapshot] = provider
            if capture_before:
                assert capture_reader is not None and operation_before is not None
                snapshot_reader = (
                    lambda reader=capture_reader, captured_operation=operation_before:
                    reader(captured_operation)
                )
            snapshot = snapshot_reader()
            if not isinstance(snapshot, RoutePreparationSnapshot):
                raise TypeError("snapshot provider must return RoutePreparationSnapshot")
            with self._lock:
                if self._confirmed_target_termination is not None:
                    return Unavailable("The target was terminated")
                stop_ticket = self._main_stop_ticket
                if stop_ticket is not None:
                    if not stop_ticket.status().settled:
                        continue
                    self._main_stop_ticket = None
                operation = self.main_operation
                scope = self.capture_scope
                if operation is not operation_before or scope is not scope_before:
                    continue
                if self._resume_in_flight() or self._arbiter.has_pending_operations:
                    return Unavailable("RDBG operation is still active")
                activation = self._worker_activation
                prebuild_worker = (
                    activation.prebuild
                    if isinstance(activation, WorkerArtifactPrebuildPort)
                    else None
                )
                if (
                    scope is not None
                    and scope.context_state is CaptureContextState.READY
                    and scope.frame_identity is CaptureFrameIdentity.CONFIRMED
                    and operation is not None
                    and operation.phase is MainPhase.SUSPENDED_CAPTURE
                ):
                    if capture_reader is not None and not capture_before:
                        continue
                    owner: MainOperation | CaptureScope | None = scope
                    policy = CaptureCellPolicy(SnapshotRouteBinding(
                        parser_target, owner=snapshot.owner, version=snapshot.version
                    ), prebuild_worker=prebuild_worker)
                elif scope is None and (operation is None or operation.terminal):
                    if capture_before:
                        continue
                    owner = operation
                    policy = MainCellPolicy(SnapshotRouteBinding(
                        parser_target, owner=snapshot.owner, version=snapshot.version
                    ), prebuild_worker=prebuild_worker)
                else:
                    return Unavailable("No stable MAIN or CAPTURE route is available")
                route = self._arbiter.current_route
                token = object()
                nonce = object()
                context = PreparationContext(token, nonce, policy, snapshot)
                self._preparations[nonce] = _PreparationRecord(
                    context, route, self._preparation_revision, snapshot, owner,
                    snapshot_reader,
                )
                # Abandoned local preparations cannot retain an unbounded history.
                if len(self._preparations) > 1024:
                    self._preparations.pop(next(iter(self._preparations)))
                return context

    def validate_preparation(
        self, context: PreparationContext, guards: object
    ) -> Current | StalePreparation | Unavailable:
        if self._snapshot_provider is None:
            return Unavailable("Statement preparation is not configured")
        with self._lock:
            record = self._preparations.get(context.preparation_nonce)
            if record is None or record.context is not context:
                return StalePreparation("preparation nonce is stale")
            snapshot_reader = record.snapshot_reader
        live = snapshot_reader()
        with self._lock:
            return self._validate_preparation_locked(context, guards, live)

    def _validate_preparation_locked(
        self, context: PreparationContext, guards: object,
        live: RoutePreparationSnapshot,
    ) -> Current | StalePreparation:
        record = self._preparations.get(context.preparation_nonce)
        if record is None or record.context is not context:
            return StalePreparation("preparation nonce is stale")
        if self._confirmed_target_termination is not None:
            return StalePreparation("The target was terminated")
        if (
            context.route_token is not record.context.route_token
            or context.policy is not record.context.policy
            or context.capabilities is not record.snapshot
            or record.revision != self._preparation_revision
            or record.route != self._arbiter.current_route
        ):
            return StalePreparation("execution route changed")
        operation = self.main_operation
        scope = self.capture_scope
        if isinstance(record.context.policy, MainCellPolicy):
            ready = scope is None and operation is record.owner and (
                operation is None or operation.terminal
            )
        else:
            ready = (
                scope is record.owner
                and scope is not None
                and scope.context_state is CaptureContextState.READY
                and scope.frame_identity is CaptureFrameIdentity.CONFIRMED
                and operation is not None
                and operation.phase is MainPhase.SUSPENDED_CAPTURE
                and not self._resume_in_flight()
            )
        if not ready:
            return StalePreparation("execution context changed")
        if self._arbiter.has_pending_operations:
            return StalePreparation("RDBG operation was admitted during preparation")
        snapshot = record.snapshot
        if (
            not isinstance(guards, RouteSnapshotGuard)
            or guards.owner is not snapshot.owner
            or guards.version != snapshot.version
            or guards.namespace_names != snapshot.namespace_names
            or guards.worker_exports != snapshot.worker_exports
            or guards.previous_methods != snapshot.previous_methods
            or guards.active_worker_handle is not snapshot.active_worker_handle
            or not isinstance(live, RoutePreparationSnapshot)
            or live.owner is not snapshot.owner
            or live.version != snapshot.version
            or live.namespace_names != snapshot.namespace_names
            or live.worker_exports != snapshot.worker_exports
            or live.previous_methods != snapshot.previous_methods
            or live.active_worker_handle is not snapshot.active_worker_handle
        ):
            return StalePreparation("namespace or Worker snapshot changed")
        return Current()

    def submit_cell(
        self, context: PreparationContext, prepared: PreparedCell,
        guards: object, receipt: SubmissionReceipt,
    ) -> Accepted | Rejected:
        """Adopt a one-use statement ticket before worker or transport effects."""

        if not isinstance(receipt, SubmissionReceipt) or receipt.ticket is not None:
            raise TypeError("an empty submission receipt is required")
        if self._snapshot_provider is None:
            return Rejected(Unavailable("Statement preparation is not configured"))
        with self._lock:
            record = self._preparations.get(context.preparation_nonce)
            if record is None or record.context is not context:
                return Rejected(StalePreparation("preparation nonce is stale"))
            snapshot_reader = record.snapshot_reader
        live = snapshot_reader()
        with self._lock:
            validity = self._validate_preparation_locked(context, guards, live)
            if isinstance(validity, StalePreparation):
                return Rejected(validity)
            record = self._preparations[context.preparation_nonce]
            if (
                not isinstance(prepared, PreparedCell)
                or prepared.route_token is not context.route_token
                or prepared.preparation_nonce is not context.preparation_nonce
            ):
                return Rejected(StalePreparation("prepared cell has another route or nonce"))
            payload = prepared.payload
            if isinstance(context.policy, MainCellPolicy):
                if not isinstance(payload, MainPreparedPayload):
                    return Rejected(StalePreparation("MAIN prepared payload is invalid"))
                statement = payload.statement
                worker_intent = payload.worker_intent
                deferred_statement = payload.deferred_statement
            else:
                if not isinstance(payload, CapturePreparedPayload):
                    return Rejected(StalePreparation("CAPTURE prepared payload is invalid"))
                statement = payload.statement
                worker_intent = payload.worker_intent
                deferred_statement = payload.deferred_statement
            if worker_intent is not None:
                if statement is not None:
                    return Rejected(StalePreparation("Worker payload has an eager statement"))
                if (
                    isinstance(context.policy, MainCellPolicy)
                    and self._planned_capture_ticket is not None
                ):
                    return Rejected(Unavailable(
                        "Worker MAIN activation cannot overtake an armed CAPTURE ticket"
                    ))
                activation = self._worker_activation
                if activation is None:
                    return Rejected(Unavailable("Worker activation is not configured"))
            elif statement is None:
                return Rejected(Unavailable("Worker artifacts or empty statements are unsupported"))
            selected_statement = deferred_statement if worker_intent is not None else statement
            if (
                isinstance(payload, CapturePreparedPayload)
                and selected_statement is not None
                and payload.dirty_roots != selected_statement.lowering.dirty_roots
            ):
                return Rejected(StalePreparation("CAPTURE dirty roots do not match lowering"))
            source = None if selected_statement is None else selected_statement.lowering.source

            def finalizer(raw_outcome: object) -> object:
                return context.policy.settle(
                    raw_outcome, prepared, self._settlement_services
                )

            def preflight() -> None:
                fresh = snapshot_reader()
                with self._lock:
                    if (
                        self._arbiter.current_route != record.route
                        or not isinstance(fresh, RoutePreparationSnapshot)
                        or fresh.owner is not record.snapshot.owner
                        or fresh.version != record.snapshot.version
                        or fresh.namespace_names != record.snapshot.namespace_names
                        or fresh.worker_exports != record.snapshot.worker_exports
                        or fresh.previous_methods != record.snapshot.previous_methods
                    ):
                        raise StalePreparedDispatch(
                            "statement snapshot changed before dispatch"
                        )

            if worker_intent is not None:
                try:
                    ticket = self._submit_worker_cell(
                        context, payload, worker_intent, source,
                        receipt=receipt, preflight=preflight, finalizer=finalizer,
                    )
                except StaleRoute:
                    return Rejected(StalePreparation("arbiter route changed"))
                self._preparations.pop(context.preparation_nonce, None)
                return Accepted(ticket)

            try:
                if isinstance(context.policy, MainCellPolicy):
                    ticket = self.submit_main(
                        source, _receipt=receipt, _before_first_effect=preflight,
                        _finalizer=finalizer,
                        _message_collector_key=statement.message_collector_key,
                        _prepared_payload=payload,
                    )
                else:
                    ticket = self.submit_capture_cell(
                        source, dirty_roots=payload.dirty_roots,
                        _receipt=receipt, _before_first_effect=preflight,
                        _finalizer=finalizer,
                        _prepared_payload=payload,
                        _message_collector_key=statement.message_collector_key,
                        _prepared_namespace_names=record.snapshot.namespace_names,
                    )
            except StaleRoute:
                return Rejected(StalePreparation("arbiter route changed"))
            self._preparations.pop(context.preparation_nonce, None)
            return Accepted(ticket)

    def _submit_worker_cell(
        self,
        context: PreparationContext,
        payload: MainPreparedPayload | CapturePreparedPayload,
        intent: WorkerCandidateIntent | PrebuiltWorkerIntent,
        source: str | None,
        *,
        receipt: SubmissionReceipt,
        preflight: Callable[[], None],
        finalizer: Callable[[object], object],
    ) -> ExecutionTicket:
        """Run post-admission Worker activation and its optional deferred statement."""

        activation_port = self._worker_activation
        if activation_port is None:
            raise RuntimeError("Worker activation was not checked")
        route = self._arbiter.current_route
        is_main = isinstance(context.policy, MainCellPolicy)
        scope = self.capture_scope
        if not is_main and (
            scope is None
            or scope.context_state is not CaptureContextState.READY
            or self.main_operation is None
            or self.main_operation.phase is not MainPhase.SUSPENDED_CAPTURE
            or self._capture_route != route
        ):
            raise StaleRoute("CAPTURE route changed")

        ticket: ExecutionTicket | None = None

        def schedule_release(lease: WorkerActivationLease, port: SessionPort) -> None:
            def cleanup(cleanup_port: SessionPort) -> Settlement:
                lease.release(port=cleanup_port)
                return Settlement(None)

            port.register_post_settlement_cleanup(cleanup)

        def plan(port: SessionPort) -> ReadyForPolicy:
            lease: WorkerActivationLease | None = None
            outcome_unknown = False
            operation: MainOperation | None = None
            try:
                preflight()
                lease = activation_port.activate(intent, port=port)
                if source is None:
                    if is_main:
                        with self._lock:
                            self._worker_activation_main_ticket = None
                    raw_outcome: object = None
                    if self._route_settlement_service() is not None:
                        from onec_runtime.execution.settlement import WorkerPublished
                        handle = getattr(lease, "handle", None)
                        if handle is None:
                            raise ProtocolError("Worker activation has no generation handle")
                        raw_outcome = WorkerPublished(
                            handle,
                            self._command_sequence if is_main else scope.identity.main_command_id,
                            OperationState.IDLE if is_main else OperationState.CAPTURED,
                        )
                    return ReadyForPolicy(raw_outcome)
                if is_main:
                    with self._lock:
                        if self.main_operation is not None and not self.main_operation.terminal:
                            raise StaleRoute("MAIN operation was admitted during Worker activation")
                        self._command_sequence += 1
                        assert isinstance(payload, MainPreparedPayload)
                        assert payload.deferred_statement is not None
                        operation = MainOperation(
                            self._command_sequence, None,
                            settler=finalizer,
                            message_collector_key=(
                                payload.deferred_statement.message_collector_key
                            ),
                        )
                        settlement = self._route_settlement_service()
                        if settlement is not None:
                            settlement.register_main(
                                operation, payload,
                                prior_capture_sequence=self._stop_sequence,
                            )
                        self.main_operation = operation
                        assert ticket is not None
                        self._main_dispatch_operations[ticket] = operation
                        self.capture_scope = None
                        self._capture_route = None
                        self._resume_ticket = None
                        self._worker_activation_main_ticket = None
                        self._main_worker_leases[operation.command_id] = lease
                    lease = None
                    stop = self._main_executor.dispatch(
                        operation, source,
                        install_workspace=lambda: self._install_main_workspace(port),
                        before_command_write=lambda: None,
                        before_continue=lambda: None,
                        port=port,
                    )
                    outcome = self._route_stop(port, operation, stop)
                    return ReadyForPolicy(outcome.value, next_route=outcome.next_route)

                assert scope is not None
                assert isinstance(payload, CapturePreparedPayload)
                scope.admit_cell_dirty_roots(payload.dirty_roots)
                settlement = self._route_settlement_service()
                if settlement is not None:
                    settlement.register_capture(
                        scope, payload,
                        base_namespace_names=context.capabilities.namespace_names,
                    )
                cell_operation = CaptureCellOperation(scope.identity)
                outcome = self._capture_cell_executor.execute(
                    scope, source, port=port,
                    shield_workspace=self._shield_capture_workspace,
                    restore_workspace=self._restore_capture_workspace,
                    cleanup=lambda worker: None,
                    result_policy=lambda result: result,
                    operation=cell_operation,
                    message_collector_key=(
                        payload.deferred_statement.message_collector_key
                        if self._capture_message_collector is not None
                        and isinstance(payload, CapturePreparedPayload)
                        and payload.deferred_statement is not None
                        else ""
                    ),
                )
                if isinstance(outcome, ConfirmedFailure):
                    raise outcome.error
                return ReadyForPolicy(outcome.value, next_route=outcome.next_route)
            except WorkerActivationUnknown as error:
                outcome_unknown = True
                error.lease.retain_outcome_unknown(port=port)
                raise
            except OutcomeUnknown:
                outcome_unknown = True
                if lease is not None:
                    lease.retain_outcome_unknown(port=port)
                if is_main:
                    with self._lock:
                        if operation is not None:
                            self._retain_main_worker_lease(operation, port)
                        if self.main_operation is not None and not self.main_operation.terminal:
                            self.main_operation.mark_unknown()
                raise
            except BaseException:
                if is_main:
                    with self._lock:
                        if operation is None:
                            self._worker_activation_main_ticket = None
                        elif operation.phase is MainPhase.ADMITTED:
                            operation.fail_before_dispatch()
                            self._schedule_main_worker_lease_release(operation, port)
                raise
            finally:
                if lease is not None and not outcome_unknown:
                    schedule_release(lease, port)

        ticket = self._arbiter.submit(
            route, plan, finalizer=finalizer, receipt=receipt,
        )
        if is_main:
            self._worker_activation_main_ticket = ticket
            self._main_dispatch_operations[ticket] = None
        self._preparation_revision += 1
        self._arbiter.dispatch(ticket)
        return ticket

    def request_stop(self, ticket: ExecutionTicket) -> StopRequestOutcome:
        """Fence the exact ticket and observe confirmed target exit locally.

        The observer waits on the ticket's mailbox only. It never reads RDBG
        events or infers target loss from an unknown/failed Stop attempt.
        """

        return self._stop_coordinator.request_stop(ticket)

    def _stop_context(self) -> StopContext:
        with self._lock:
            operation = self.main_operation
            scope = self.capture_scope
            target = (
                scope.identity.target_id if scope is not None else
                operation.target if operation is not None and operation.target is not None
                else self._initial_target_id
            )
            return StopContext(operation, scope, target)

    def _stop_cancelled_before_effect(
        self, ticket: ExecutionTicket, context: StopContext,
    ) -> None:
        with self._lock:
            operation = context.operation
            if self.main_operation is operation and operation is not None and (
                self._main_dispatch_operations.get(ticket) is operation
                and operation.phase is MainPhase.ADMITTED
            ):
                operation.fail_before_dispatch()
            if self._main_stop_ticket is ticket:
                self._main_stop_ticket = None
            if self._worker_activation_main_ticket is ticket:
                self._worker_activation_main_ticket = None
            self._preparation_revision += 1

    def _stop_confirmed_exit(
        self, context: StopContext, evidence: TargetExitProof,
    ) -> None:
        with self._lock:
            if self._confirmed_target_termination is not None:
                return
            operation = context.operation
            scope = context.scope
            if self.main_operation is operation and operation is not None and not operation.terminal:
                operation.mark_lost()
            if self.capture_scope is scope and scope is not None:
                scope.mark_lost()
                self._capture_route = None
                ledger = self._capture_evaluation_ledger
                if ledger is not None:
                    ledger.notify_scope_changed()
            self._confirmed_target_termination = evidence
            self._preparation_revision += 1

    def require_main_prepared_cell(
        self, context: PreparationContext, prepared: PreparedCell,
    ) -> None:
        """Reject a non-MAIN or substituted preparation before admission."""

        with self._lock:
            record = self._preparations.get(context.preparation_nonce)
            if (
                record is None
                or record.context is not context
                or not isinstance(context.policy, MainCellPolicy)
                or not isinstance(prepared.payload, MainPreparedPayload)
                or prepared.route_token is not context.route_token
                or prepared.preparation_nonce is not context.preparation_nonce
            ):
                raise ProtocolError("Prepared cell does not belong to MAIN")

    def main_dispatch_evidence(self, ticket: ExecutionTicket) -> bool | None:
        """Report exact user MAIN Continue entry for one admitted ticket.

        ``None`` means this ticket can still enter Continue; Worker activation
        or command-field writes alone never prove user BSL dispatch. A settled
        Worker-only ticket and confirmed pre-Continue failures return false.
        """

        with self._lock:
            if ticket not in self._main_dispatch_operations:
                raise ProtocolError("MAIN dispatch ticket is not owned by this controller")
            operation = self._main_dispatch_operations[ticket]
            if operation is not None:
                if operation.command_dispatch_attempted:
                    return True
                if operation.phase is MainPhase.FAILED_BEFORE_DISPATCH:
                    return False
            return False if ticket.status().settled else None

    def _main_worker_activation_pending(self) -> bool:
        ticket = self._worker_activation_main_ticket
        if ticket is None:
            return False
        if ticket.status().settled:
            self._worker_activation_main_ticket = None
            return False
        return True

    @staticmethod
    def _schedule_worker_lease_release(
        lease: WorkerActivationLease, port: SessionPort,
    ) -> None:
        def cleanup(cleanup_port: SessionPort) -> Settlement:
            lease.release(port=cleanup_port)
            return Settlement(None)

        port.register_post_settlement_cleanup(cleanup)

    def _schedule_main_worker_lease_release(
        self, operation: MainOperation, port: SessionPort,
    ) -> None:
        lease = self._main_worker_leases.get(operation.command_id)
        if lease is None:
            return

        def cleanup(cleanup_port: SessionPort) -> Settlement:
            lease.release(port=cleanup_port)
            with self._lock:
                if self._main_worker_leases.get(operation.command_id) is lease:
                    self._main_worker_leases.pop(operation.command_id)
            return Settlement(None)

        port.register_post_settlement_cleanup(cleanup)

    def _worker_diagnostic_evidence(
        self,
        lease: WorkerActivationLease | None,
    ) -> tuple[str | None, tuple[WorkerDiagnosticArtifact, ...]]:
        """Best-effort evidence from an operation's already-held Worker lease."""

        activation = self._worker_activation
        reader = (
            None if activation is None
            else getattr(activation, "diagnostic_artifacts_for_lease", None)
        )
        if lease is None or not callable(reader):
            return None, ()
        try:
            artifacts = reader(lease)
            if type(artifacts) is not tuple or not artifacts or any(
                not isinstance(item, WorkerDiagnosticArtifact) for item in artifacts
            ):
                return None, ()
            manifests = {item.manifest_sha256 for item in artifacts}
            if len(manifests) != 1:
                return None, ()
            return manifests.pop(), artifacts
        except BaseException:
            # A confirmed operation outcome must not depend on enrichment.
            return None, ()

    def _with_capture_worker_diagnostic_evidence(
        self,
        outcome: Settlement,
        lease: WorkerActivationLease | None,
    ) -> Settlement:
        """Attach exact held-pin evidence only to a confirmed BSL error."""

        from onec_runtime.execution.reply_publication import CaptureRemoteOutcome

        remote_outcome = outcome.value
        if (
            not isinstance(remote_outcome, CaptureRemoteOutcome)
            or not remote_outcome.evaluation.error_occurred
        ):
            return outcome
        manifest_sha256, artifacts = self._worker_diagnostic_evidence(lease)
        return Settlement(
            replace(
                remote_outcome,
                pinned_manifest_sha256=manifest_sha256,
                pinned_artifacts=artifacts,
            ),
            next_route=outcome.next_route,
        )

    def _retain_main_worker_lease(
        self, operation: MainOperation, port: SessionPort,
    ) -> None:
        lease = self._main_worker_leases.get(operation.command_id)
        if lease is not None:
            lease.retain_outcome_unknown(port=port)

    def submit_main(
        self, instruction: str, *,
        _receipt: SubmissionReceipt | None = None,
        _before_first_effect: Callable[[], None] | None = None,
        _finalizer: Callable[[object], object] | None = None,
        _message_collector_key: str = "",
        _prepared_payload: MainPreparedPayload | None = None,
    ) -> ExecutionTicket:
        """Admit one MAIN command and return its first-stop ticket."""

        if not isinstance(instruction, str) or not instruction.strip():
            raise ValueError("MAIN instruction must be non-empty text")
        with self._lock:
            if self._main_worker_activation_pending():
                raise ProtocolError("A MAIN Worker activation is still active")
            if self._confirmed_target_termination is not None:
                raise ProtocolError("The target was terminated")
            if self.main_operation is not None and not self.main_operation.terminal:
                raise ProtocolError("A MAIN command is still active")
            route = self._arbiter.current_route
            planned_capture_ticket = self._planned_capture_ticket
            self._command_sequence += 1
            operation = MainOperation(
                self._command_sequence, None,
                settler=_finalizer,
                message_collector_key=_message_collector_key,
            )
            self.main_operation = operation
            self.capture_scope = None
            retired_ledger = self._capture_evaluation_ledger
            self._capture_evaluation_ledger = None
            if retired_ledger is not None:
                retired_ledger.notify_scope_changed()
            self._capture_route = None
            self._resume_ticket = None

            def plan(port: SessionPort) -> Settlement | ReadyForPolicy:
                try:
                    if _before_first_effect is not None:
                        _before_first_effect()
                    activation = self._worker_activation
                    if activation is not None:
                        lease = activation.pin_active(port=port)
                        if lease is not None:
                            self._main_worker_leases[operation.command_id] = lease
                    stop = self._main_executor.dispatch(
                        operation,
                        instruction,
                        install_workspace=lambda: self._install_main_workspace(port),
                        before_command_write=lambda: None,
                        before_continue=lambda: None,
                        port=port,
                    )
                    outcome = self._route_stop(port, operation, stop)
                except OutcomeUnknown:
                    self._retain_main_worker_lease(operation, port)
                    raise
                except BaseException:
                    if operation.phase is MainPhase.ADMITTED:
                        operation.fail_before_dispatch()
                        self._schedule_main_worker_lease_release(operation, port)
                    raise
                if operation.settler is None:
                    return outcome
                return ReadyForPolicy(
                    outcome.value, next_route=outcome.next_route
                )

            ticket: ExecutionTicket | None = None
            publication = _receipt or SubmissionReceipt()
            try:
                settlement = self._route_settlement_service()
                if settlement is not None and _prepared_payload is not None:
                    settlement.register_main(
                        operation, _prepared_payload,
                        prior_capture_sequence=self._stop_sequence,
                        capture_ticket=planned_capture_ticket,
                    )
                ticket = self._arbiter.submit(
                    route, plan, finalizer=operation.settler,
                    receipt=publication,
                )
                self._main_dispatch_operations[ticket] = operation
                self._planned_capture_ticket = None
                self._main_stop_ticket = ticket
                self._preparation_revision += 1
                self._arbiter.dispatch(ticket)
            except BaseException:
                published = publication.ticket
                owned_ticket = (
                    ticket if ticket is not None else
                    published if isinstance(published, ExecutionTicket) else None
                )
                cancelled_before_effect = owned_ticket is None
                if owned_ticket is not None:
                    cancelled_before_effect = owned_ticket.cancel_queued()
                    if not cancelled_before_effect and owned_ticket.status().settled:
                        try:
                            owned_ticket.wait_settled(timeout=0)
                        except CancelledBeforeEffect:
                            cancelled_before_effect = True
                        except Exception:
                            pass
                if cancelled_before_effect:
                    if (
                        owned_ticket is not None
                        and _receipt is not None
                        and _receipt.ticket is owned_ticket
                    ):
                        # The accepted MAIN command remains visible as a
                        # terminal pre-dispatch operation to its caller.
                        operation.fail_before_dispatch()
                        if self._main_stop_ticket is owned_ticket:
                            self._main_stop_ticket = None
                    else:
                        if owned_ticket is not None:
                            self._main_dispatch_operations.pop(owned_ticket, None)
                        self._planned_capture_ticket = planned_capture_ticket
                        if settlement is not None and _prepared_payload is not None:
                            settlement.discard_main(operation)
                        if self._main_stop_ticket is owned_ticket:
                            self._main_stop_ticket = None
                        self.main_operation = None
                        self._command_sequence -= 1
                raise
            return ticket

    def submit_capture_cell(
        self,
        lowered_source: str,
        *,
        dirty_roots: tuple[str, ...] = (),
        result_policy: Callable[[object], object] | None = None,
        _receipt: SubmissionReceipt | None = None,
        _before_first_effect: Callable[[], None] | None = None,
        _finalizer: Callable[[object], object] | None = None,
        _prepared_payload: CapturePreparedPayload | None = None,
        _message_collector_key: str = "",
        _prepared_namespace_names: tuple[str, ...] = (),
    ) -> ExecutionTicket:
        """Run one cell inside the current stop; policy interprets its result."""

        with self._lock:
            if self._resume_in_flight():
                raise ProtocolError("CAPTURE resume has already been admitted")
            scope = self.capture_scope
            operation = self.main_operation
            route = self._capture_route
            if (
                scope is None
                or scope.context_state is not CaptureContextState.READY
                or operation is None
                or operation.phase is not MainPhase.SUSPENDED_CAPTURE
                or route is None
            ):
                raise ProtocolError("No ready CAPTURE stop is available")
            selected_policy = result_policy or (lambda result: result)
            cell_operation = CaptureCellOperation(scope.identity)
            ledger = self._capture_evaluation_ledger
            if ledger is None or ledger.identity != scope.identity:
                raise ProtocolError("CAPTURE evaluation ledger is unavailable")
            receipt_id = f"capture-{uuid4().hex}"
            worker_lease = _CaptureWorkerLeaseSlot()

            def settle_ledger(outcome: object) -> object:
                assert _finalizer is not None
                published = _finalizer(outcome)
                if getattr(published, "succeeded", False) is True:
                    ledger.complete(receipt_id)
                else:
                    # Only the finalizer's already-public success bit crosses
                    # this boundary; raw BSL result/error text remains private.
                    ledger.fail(receipt_id, "CAPTURE evaluation failed")
                return published

            def plan(port: SessionPort) -> Settlement | ReadyForPolicy | ConfirmedFailure:
                lease: WorkerActivationLease | None = None
                try:
                    if _before_first_effect is not None:
                        _before_first_effect()
                    activation = self._worker_activation
                    if activation is not None:
                        lease = activation.pin_active(port=port)
                        worker_lease.lease = lease
                        if lease is not None:
                            self._schedule_worker_lease_release(lease, port)
                    scope.admit_cell_dirty_roots(dirty_roots)
                except Exception as error:
                    # These checks are local and precede the user evalExpr.
                    # Publish the confirmed rejection before its ticket wakes.
                    ledger.fail(receipt_id, "CAPTURE evaluation preparation failed")
                    return ConfirmedFailure(error)
                outcome = self._capture_cell_executor.execute(
                    scope,
                    lowered_source,
                    port=port,
                    shield_workspace=self._shield_capture_workspace,
                    restore_workspace=self._restore_capture_workspace,
                    cleanup=lambda worker: None,
                    result_policy=selected_policy,
                    operation=cell_operation,
                    message_collector_key=(
                        _message_collector_key
                        if self._capture_message_collector is not None else ""
                    ),
                )
                if isinstance(outcome, ConfirmedFailure):
                    ledger.fail(receipt_id, "CAPTURE evaluation failed")
                    return outcome
                outcome = self._with_capture_worker_diagnostic_evidence(
                    outcome, lease,
                )
                if _finalizer is None:
                    ledger.complete(receipt_id)
                    return outcome
                return ReadyForPolicy(
                    outcome.value, next_route=outcome.next_route
                )

            settlement = self._route_settlement_service()
            # Reserve the sole per-stop CAPTURE slot before placing an arbiter
            # ticket in its queue. A competing client therefore cannot leave
            # an undispatchable queued ticket behind.
            ledger.begin(receipt_id, CaptureEvaluationKind.USER_BSL)
            try:
                if settlement is not None and _prepared_payload is not None:
                    settlement.register_capture(
                        scope, _prepared_payload,
                        base_namespace_names=_prepared_namespace_names,
                    )
            except BaseException:
                ledger.discard_unstarted(receipt_id)
                raise
            publication = _receipt or SubmissionReceipt()
            ticket: ExecutionTicket | None = None
            observer: Thread | None = None
            try:
                ticket = self._arbiter.submit(
                    route, plan,
                    finalizer=settle_ledger if _finalizer is not None else None,
                    receipt=publication,
                )
                self._capture_cell_operations[ticket] = _CaptureCellRepair(
                    cell_operation, scope, selected_policy, _finalizer is not None,
                    ledger, receipt_id, worker_lease,
                )
                self._preparation_revision += 1
                self._arbiter.dispatch(ticket)
                observer = Thread(
                    target=_observe_capture_ticket,
                    args=(ticket, ledger, receipt_id),
                    name="onec-capture-outcome-observer",
                    daemon=True,
                )
                observer.start()
            except BaseException:
                published = publication.ticket
                owned_ticket = (
                    ticket if ticket is not None else
                    published if isinstance(published, ExecutionTicket) else None
                )
                cancelled_before_effect = owned_ticket is None
                if owned_ticket is not None:
                    cancelled_before_effect = owned_ticket.cancel_queued()
                    if not cancelled_before_effect and owned_ticket.status().settled:
                        try:
                            owned_ticket.wait_settled(timeout=0)
                        except CancelledBeforeEffect:
                            cancelled_before_effect = True
                        except Exception:
                            pass
                if cancelled_before_effect:
                    if owned_ticket is not None:
                        self._capture_cell_operations.pop(owned_ticket, None)
                    ledger.discard_unstarted(receipt_id)
                    if settlement is not None and _prepared_payload is not None:
                        settlement.discard_capture(_prepared_payload)
                elif owned_ticket is not None and (
                    observer is None or observer.ident is None
                ):
                    # Dispatch may have entered transport before interruption.
                    # Retain a local observer for its later confirmed outcome.
                    Thread(
                        target=_observe_capture_ticket,
                        args=(owned_ticket, ledger, receipt_id),
                        name="onec-capture-outcome-observer",
                        daemon=True,
                    ).start()
                raise
            return ticket

    def _route_settlement_service(self):
        """Use typed publication only when the composed public service is bound."""

        from onec_runtime.execution.settlement import RouteSettlementService

        service = self._settlement_services
        return service if isinstance(service, RouteSettlementService) else None

    def repair_capture_cell_after_restore(self, ticket: ExecutionTicket) -> None:
        """Resume one ticket whose confirmed eval lost its workspace restore.

        The same operation record supplies the original result. A post-dispatch
        ambiguous restore remains blocked by the arbiter port until its remote
        outcome is established; this method cannot repeat that command blindly.
        """

        with self._lock:
            repair = self._capture_cell_operations.get(ticket)
            scope = self.capture_scope
            if (
                repair is None
                or scope is not repair.scope
                or scope is None
                or scope.context_state is not CaptureContextState.READY
                or scope.frame_identity is not CaptureFrameIdentity.CONFIRMED
                or ticket is not self._arbiter.active_ticket
                or ticket.status().phase != "unknown"
                or repair.operation.confirmed_result is None
                or repair.operation.workspace_restored
                or self._capture_route != self._arbiter.current_route
            ):
                raise ProtocolError("No confirmed CAPTURE restore can be repaired")

            def plan(port: SessionPort) -> Settlement | ReadyForPolicy | ConfirmedFailure:
                outcome = self._capture_cell_executor.repair_confirmed_result(
                    repair.operation,
                    repair.scope,
                    port=port,
                    restore_workspace=self._restore_capture_workspace,
                    cleanup=lambda worker: None,
                    result_policy=repair.result_policy,
                )
                if isinstance(outcome, ConfirmedFailure):
                    repair.ledger.fail(
                        repair.receipt_id, "CAPTURE evaluation failed",
                    )
                    return outcome
                outcome = self._with_capture_worker_diagnostic_evidence(
                    outcome, repair.worker_lease.lease,
                )
                if repair.policy_bound:
                    return ReadyForPolicy(
                        outcome.value, next_route=outcome.next_route
                    )
                repair.ledger.complete(repair.receipt_id)
                return outcome

            self._arbiter.reconcile(ticket, plan)

    def reconcile_capture_pending_eval(self, ticket: ExecutionTicket) -> None:
        """Observe an accepted CAPTURE eval and finish its original ticket."""

        with self._lock:
            repair = self._capture_cell_operations.get(ticket)
            scope = self.capture_scope
            status = ticket.status()
            pending = status.pending_capability
            if (
                repair is None
                or scope is not repair.scope
                or scope is None
                or scope.context_state is not CaptureContextState.READY
                or scope.frame_identity is not CaptureFrameIdentity.CONFIRMED
                or ticket is not self._arbiter.active_ticket
                or status.phase != "unknown"
                or pending is None
                or not repair.operation.evaluation_started
                or self._capture_route != self._arbiter.current_route
            ):
                raise ProtocolError("No owned CAPTURE eval can be reconciled")

            awaiting_messages = repair.operation.confirmed_result is not None
            if awaiting_messages and (
                not repair.operation.workspace_restored
                or not repair.operation.message_collection_started
                or repair.operation.message_collection_complete
            ):
                raise ProtocolError("No owned CAPTURE message eval can be reconciled")

            def plan(port: SessionPort) -> Settlement | ReadyForPolicy | ConfirmedFailure:
                reconcile = (
                    self._capture_cell_executor.reconcile_pending_messages
                    if awaiting_messages
                    else self._capture_cell_executor.reconcile_pending_result
                )
                outcome = reconcile(
                    repair.operation,
                    repair.scope,
                    pending,
                    port=port,
                    restore_workspace=self._restore_capture_workspace,
                    cleanup=lambda worker: None,
                    result_policy=repair.result_policy,
                )
                if isinstance(outcome, ConfirmedFailure):
                    repair.ledger.fail(
                        repair.receipt_id, "CAPTURE evaluation failed",
                    )
                    return outcome
                outcome = self._with_capture_worker_diagnostic_evidence(
                    outcome, repair.worker_lease.lease,
                )
                if repair.policy_bound:
                    return ReadyForPolicy(
                        outcome.value, next_route=outcome.next_route
                    )
                repair.ledger.complete(repair.receipt_id)
                return outcome

            self._arbiter.reconcile(ticket, plan)

    def begin_continuation_admission(
        self, spec: ContinuationAttemptSpec,
        locations: tuple[ModuleLocation, ...],
    ) -> _ContinuationAdmission:
        """Plan one successor before writeback, without entering RDBG."""

        if not isinstance(spec, ContinuationAttemptSpec):
            raise TypeError("continuation attempt spec is required")
        if type(locations) is not tuple or any(
            type(location) is not ModuleLocation for location in locations
        ):
            raise TypeError("successor capture locations are invalid")
        if len(set(locations)) != len(locations):
            raise ValueError("successor capture locations must be unique")
        with self._lock:
            scope = self.capture_scope
            operation = self.main_operation
            route = self._capture_route
            if (
                scope is None
                or scope.context_state is not CaptureContextState.READY
                or scope.frame_identity is not CaptureFrameIdentity.CONFIRMED
                or operation is None
                or operation.phase is not MainPhase.SUSPENDED_CAPTURE
                or route is None
                or route != self._arbiter.current_route
                or self._resume_in_flight()
            ):
                raise ProtocolError("Continuation requires the current CAPTURE stop")
            if self._continuation_admission is not None:
                raise ProtocolError("A continuation attempt is already admitted")
            if spec.attempt_id in self._continuation_attempts:
                raise ProtocolError("Continuation attempt ID was already used")
            if self._arbiter.has_pending_operations:
                raise ProtocolError("RDBG activity prevents continuation admission")
            if locations and self._breakpoint_routes is None:
                raise ProtocolError("Successor capture requires a shared breakpoint workspace")
            settlement = self._route_settlement_service()
            if settlement is None:
                raise ProtocolError("MAIN publication is unavailable")
            next_sequence = settlement.next_capture_stop_sequence(operation)
            ticket = (
                CaptureCorrelationTicket(
                    f"capture_{uuid4().hex}", operation.command_id, next_sequence,
                )
                if locations else None
            )
            admission = _ContinuationAdmission(
                self, scope, operation, route, spec, locations, ticket,
                self._registry,
            )
            self._continuation_admission = admission
            self._continuation_attempts[spec.attempt_id] = admission
            return admission

    def _require_continuation_admission(
        self, admission: _ContinuationAdmission,
    ) -> None:
        if (
            admission.closed
            or self._continuation_admission is not admission
            or self.capture_scope is not admission.scope
            or self.main_operation is not admission.operation
            or self._capture_route != admission.route
            or self._arbiter.current_route != admission.route
            or admission.operation.phase is not MainPhase.SUSPENDED_CAPTURE
            or admission.scope.context_state is not CaptureContextState.READY
            or admission.scope.frame_identity is not CaptureFrameIdentity.CONFIRMED
        ):
            raise ProtocolError("Continuation admission belongs to another stop")

    def _rollback_continuation_admission(
        self, admission: _ContinuationAdmission,
    ) -> None:
        """Restore a confirmed export failure to the same paused frame."""

        with self._lock:
            if admission.closed:
                return
            if self._continuation_admission is not admission:
                raise ProtocolError("Continuation admission is no longer current")
            if not admission.consumed:
                self._continuation_admission = None
                admission.closed = True
                return
            scope = admission.scope
            ledger = scope.writeback_ledger
            active_ledger = self._capture_evaluation_ledger
            if (
                admission.continue_state != "unattempted"
                or self.capture_scope is not scope
                or self.main_operation is not admission.operation
                or admission.operation.phase is not MainPhase.SUSPENDED_CAPTURE
                or scope.context_state is not CaptureContextState.READY
                or scope.frame_identity is not CaptureFrameIdentity.CONFIRMED
                or self._capture_route != admission.route
                or self._arbiter.current_route != admission.route
                or self._resume_in_flight()
                or self._arbiter.has_pending_operations
                or ledger is None
                or ledger.disposition is not WritebackDisposition.PAUSED_EXPORT_FAILED
                or active_ledger is None
                or active_ledger.identity != scope.identity
                or any(
                    ledger.record(root).phase not in {
                        RootWritePhase.UNATTEMPTED, RootWritePhase.FAILED,
                    }
                    or (
                        ledger.record(root).phase is RootWritePhase.FAILED
                        and ledger.record(root).failed_stage != "export"
                    )
                    for root in ledger.roots
                )
            ):
                raise ProtocolError("Continuation cannot restore this CAPTURE stop")
            restore_workspace = self._registry != admission.original_registry
            if restore_workspace:
                routes = self._breakpoint_routes
                if routes is None:
                    raise ProtocolError("CAPTURE breakpoint workspace cannot be restored")

                def restore(port: SessionPort) -> Settlement:
                    routes.rearm_captured_successor(
                        self._registry, admission.original_registry.captures,
                        port=port,
                    )
                    with self._lock:
                        self._registry = admission.original_registry
                    return Settlement(None)

                ticket = self._submit_direct_ticket(admission.route, restore)
            else:
                ticket = None
        if ticket is not None:
            while not ticket.status().settled:
                if ticket.wait_unknown(timeout=1.0):
                    raise ProtocolError(
                        "CAPTURE breakpoint rollback outcome is unknown"
                    )
            ticket.wait_settled(0)
        with self._lock:
            if self._continuation_admission is not admission:
                raise ProtocolError("Continuation admission changed during rollback")
            assert ledger is not None and active_ledger is not None
            admission.frozen_root_statuses = self.continuation_attempt_evidence(
                admission.spec.attempt_id,
            ).root_statuses
            scope.discard_unmodified_writeback()
            active_ledger.discard_resuming()
            self._continuation_admission = None
            admission.closed = True

    def continuation_attempt_evidence(
        self, attempt_id: str,
    ) -> ContinuationAttemptEvidence:
        """Return ordered frame-write and Continue evidence for one attempt."""

        with self._lock:
            try:
                admission = self._continuation_attempts[attempt_id]
            except KeyError as error:
                raise ProtocolError("continuation attempt is unknown") from error
            if admission.frozen_root_statuses is not None:
                return ContinuationAttemptEvidence(
                    admission.frozen_root_statuses, admission.continue_state,
                )
            ledger = admission.scope.writeback_ledger
            statuses: list[tuple[str, str]] = []
            for root in admission.spec.dirty_roots:
                phase = (
                    RootWritePhase.UNATTEMPTED if ledger is None
                    else ledger.record(root).phase
                )
                status = {
                    RootWritePhase.UNATTEMPTED: "unattempted",
                    RootWritePhase.EXPORT_PENDING: "unattempted",
                    RootWritePhase.EXPORTED: "unattempted",
                    RootWritePhase.MODIFY_SENT: "sent",
                    RootWritePhase.SUCCEEDED: "succeeded",
                    RootWritePhase.FAILED: "failed",
                    RootWritePhase.UNKNOWN: "outcome_unknown",
                }[phase]
                statuses.append((root, status))
            return ContinuationAttemptEvidence(
                tuple(statuses), admission.continue_state,
            )

    def submit_resume(
        self, *, dirty_roots: tuple[str, ...] = (),
        successor_locations: tuple[ModuleLocation, ...] | None = None,
        continuation_attempt_id: str | None = None,
    ) -> ExecutionTicket:
        """Rearm successor points, write dirty roots and resume the same MAIN."""

        with self._lock:
            admission: _ContinuationAdmission | None = None
            if continuation_attempt_id is None and self._continuation_admission is not None:
                raise ProtocolError("An admitted continuation attempt must be used")
            if continuation_attempt_id is not None:
                admission = self._continuation_admission
                if (
                    admission is None
                    or admission.spec.attempt_id != continuation_attempt_id
                    or admission.consumed
                    or successor_locations is not None
                    or dirty_roots != admission.spec.dirty_roots
                ):
                    raise ProtocolError("Continuation attempt is not admitted")
                self._require_continuation_admission(admission)
                successor_locations = admission.locations
            if self._resume_in_flight():
                raise ProtocolError("CAPTURE resume has already been admitted")
            scope = self.capture_scope
            operation = self.main_operation
            route = self._capture_route
            if (
                scope is None
                or scope.context_state is not CaptureContextState.READY
                or operation is None
                or operation.phase is not MainPhase.SUSPENDED_CAPTURE
                or route is None
            ):
                raise ProtocolError("No ready CAPTURE stop can be resumed")
            if scope.temporary_cleanup_debts:
                raise ProtocolError("CAPTURE temporary cleanup debt requires repair")
            if type(dirty_roots) is not tuple:
                raise TypeError("explicit dirty roots must be an immutable tuple")
            for root in dirty_roots:
                build_live_capture_root_transfer_call(root)
            if scope.writeback_ledger is not None:
                frozen = {root.casefold() for root in scope.dirty_roots}
                if any(root.casefold() not in frozen for root in dirty_roots):
                    raise ProtocolError(
                        "CAPTURE writeback cannot admit a new root after resume began"
                    )
            if successor_locations is not None:
                if type(successor_locations) is not tuple or any(
                    type(location) is not ModuleLocation
                    for location in successor_locations
                ):
                    raise TypeError("successor capture locations are invalid")
                if self._breakpoint_routes is None:
                    raise ProtocolError(
                        "CAPTURE successor rearm requires a shared breakpoint workspace"
                    )

            def plan(port: SessionPort) -> Settlement | ReadyForPolicy:
                try:
                    if scope.writeback_ledger is None:
                        scope.admit_cell_dirty_roots(dirty_roots)
                    if successor_locations is not None:
                        routes = self._breakpoint_routes
                        assert routes is not None
                        routes.rearm_captured_successor(
                            self._registry, successor_locations, port=port,
                        )
                        with self._lock:
                            if (
                                self.capture_scope is not scope
                                or self.main_operation is not operation
                                or self._capture_route != route
                            ):
                                raise ProtocolError(
                                    "CAPTURE successor route changed during rearm"
                                )
                            self._registry = BreakpointRegistry(
                                self._registry.service, successor_locations,
                                self._registry.users,
                            )
                    ledger = scope.begin_writeback()
                    assert scope.kernel_stack_level is not None
                    self._capture_writeback_executor.flush(
                        port, ledger, stack_level=scope.kernel_stack_level
                    )
                    self._capture_executor.end_scope(
                        scope, port=CaptureSetupAdapter(port)
                    )
                    if admission is not None:
                        admission.continue_state = "planned"
                    try:
                        self._main_executor.continue_command(operation, port=port)
                    except BaseException:
                        if admission is not None and operation.phase is MainPhase.UNKNOWN:
                            admission.continue_state = "outcome_unknown"
                        raise
                    if admission is not None:
                        admission.continue_state = "acknowledged"
                except BaseException:
                    if operation.phase is MainPhase.UNKNOWN:
                        scope.mark_unverified()
                        self._retain_main_worker_lease(operation, port)
                    raise
                scope.mark_closed()
                with self._lock:
                    self.capture_scope = None
                    retired_ledger = self._capture_evaluation_ledger
                    self._capture_evaluation_ledger = None
                    self._capture_route = None
                    self._resume_ticket = None
                if retired_ledger is not None:
                    retired_ledger.notify_scope_changed()
                next_route = self._next_route("main")
                port.handoff_route(next_route)
                stop = self._main_executor.await_stop(port=port)
                outcome = self._route_stop(port, operation, stop)
                if operation.settler is None:
                    return outcome
                return ReadyForPolicy(
                    outcome.value, next_route=outcome.next_route
                )

            active_ledger = self._capture_evaluation_ledger
            if active_ledger is None or active_ledger.identity != scope.identity:
                raise ProtocolError("CAPTURE evaluation ledger is unavailable")
            active_ledger.mark_resuming()

            def admitted(ticket: ExecutionTicket) -> None:
                if admission is not None:
                    admission.resume_ticket = ticket
                    admission.consumed = True
                self._resume_ticket = ticket
                self._main_stop_ticket = ticket
                self._preparation_revision += 1

            def cancel_before_effect() -> None:
                active_ledger.discard_resuming()
                if admission is not None:
                    admission.resume_ticket = None
                    admission.consumed = False
                self._resume_ticket = None
                self._main_stop_ticket = None

            try:
                if admission is not None and admission.ticket is not None:
                    settlement = self._route_settlement_service()
                    assert settlement is not None
                    settlement.rebind_next_capture_ticket(
                        operation, admission.ticket,
                    )
                return self._submit_direct_ticket(
                    route, plan, finalizer=operation.settler,
                    on_admitted=admitted,
                    on_pre_effect_cancel=cancel_before_effect,
                )
            except BaseException:
                if self._resume_ticket is None and active_ledger.status().phase is CapturePhase.RESUMING:
                    active_ledger.discard_resuming()
                raise

    def submit_capture_variable(
        self, name: str, *, stack_level: int = 0
    ) -> ExecutionTicket:
        """Read one user-frame variable in the current CAPTURE stop."""

        with self._lock:
            if self._resume_in_flight():
                raise ProtocolError("CAPTURE resume has already been admitted")
            scope = self.capture_scope
            operation = self.main_operation
            route = self._capture_route
            if (
                scope is None
                or scope.context_state is not CaptureContextState.READY
                or operation is None
                or operation.phase is not MainPhase.SUSPENDED_CAPTURE
                or route is None
            ):
                raise ProtocolError("No ready CAPTURE stop is available")

            def admitted(_ticket: ExecutionTicket) -> None:
                self._preparation_revision += 1

            return submit_capture_variable_plan(
                scope, route, self._capture_inspection_executor,
                lambda selected_route, plan: self._submit_direct_ticket(
                    selected_route, plan, on_admitted=admitted,
                ),
                name, stack_level=stack_level,
            )

    def submit_capture_variable_page(
        self, *, stack_level: int, start: int, stop: int,
        role: VariableRole = VariableRole.VARIABLES,
        parameter_names: tuple[str, ...] = (),
    ) -> ExecutionTicket:
        """Read a bounded page of safe variable names from the stopped frame."""

        with self._lock:
            if self._resume_in_flight():
                raise ProtocolError("CAPTURE resume has already been admitted")
            scope = self.capture_scope
            operation = self.main_operation
            route = self._capture_route
            if (
                scope is None
                or scope.context_state is not CaptureContextState.READY
                or operation is None
                or operation.phase is not MainPhase.SUSPENDED_CAPTURE
                or route is None
            ):
                raise ProtocolError("No ready CAPTURE stop is available")

            def admitted(_ticket: ExecutionTicket) -> None:
                self._preparation_revision += 1

            return submit_capture_page_plan(
                scope, route, self._capture_inspection_executor,
                lambda selected_route, plan: self._submit_direct_ticket(
                    selected_route, plan, on_admitted=admitted,
                ),
                stack_level=stack_level, start=start, stop=stop,
                role=role, parameter_names=parameter_names,
            )

    def submit_capture_typed_variable_page(
        self, *, stack_level: int, start: int, stop: int,
        role: VariableRole = VariableRole.VARIABLES,
        parameter_names: tuple[str, ...] = (),
    ) -> ExecutionTicket:
        """Read bounded typed metadata from a user frame in this CAPTURE stop."""

        with self._lock:
            if self._resume_in_flight():
                raise ProtocolError("CAPTURE resume has already been admitted")
            scope = self.capture_scope
            operation = self.main_operation
            route = self._capture_route
            if (
                scope is None
                or scope.context_state is not CaptureContextState.READY
                or operation is None
                or operation.phase is not MainPhase.SUSPENDED_CAPTURE
                or route is None
            ):
                raise ProtocolError("No ready CAPTURE stop is available")

            def admitted(_ticket: ExecutionTicket) -> None:
                self._preparation_revision += 1

            return submit_capture_typed_page_plan(
                scope, route, self._capture_inspection_executor,
                lambda selected_route, plan: self._submit_direct_ticket(
                    selected_route, plan, on_admitted=admitted,
                ),
                stack_level=stack_level, start=start, stop=stop,
                role=role, parameter_names=parameter_names,
            )

    def require_capture_manager_metadata_ready(self, scope: CaptureScope) -> None:
        """Check the exact local CAPTURE stop before a cached metadata read."""

        with self._lock:
            self._require_capture_manager_metadata_ready_locked(scope)

    def register_capture_table_descriptor(
        self, descriptor: CaptureSelectedTableDescriptor,
    ) -> str:
        """Mint a selected-table key only after its schema was confirmed."""

        if not isinstance(descriptor, CaptureSelectedTableDescriptor):
            raise TypeError("CAPTURE selected table descriptor is invalid")
        with self._lock:
            self._require_capture_manager_metadata_ready_locked(descriptor.scope)
            return self._capture_private_data_plane.register_descriptor(descriptor)

    def require_capture_table_descriptor(
        self, handle: str, scope: CaptureScope,
        *, allow_pending: bool = False,
    ) -> CaptureSelectedTableDescriptor:
        """Resolve one controller-owned key against the exact stopped scope."""

        with self._lock:
            self._require_capture_manager_metadata_ready_locked(
                scope, allow_pending=allow_pending,
            )
            return self._capture_private_data_plane.require_descriptor(handle, scope)

    def _require_capture_manager_metadata_ready_locked(
        self, scope: CaptureScope, *, allow_pending: bool = False,
    ) -> None:
        operation = self.main_operation
        ledger = self._capture_evaluation_ledger
        if (
            self._continuation_admission is not None
            or self._resume_in_flight()
            or self.capture_scope is not scope
            or scope.context_state is not CaptureContextState.READY
            or scope.frame_identity is not CaptureFrameIdentity.CONFIRMED
            or not scope.published
            or scope.inspection_target_id != scope.identity.target_id
            or scope.frame_stack_level is None
            or scope.kernel_stack_level is None
            or operation is None
            or operation.phase is not MainPhase.SUSPENDED_CAPTURE
            or operation.pending_stop is not scope.stop
            or self._capture_route is None
            or self._capture_route != self._arbiter.current_route
            or ledger is None
            or ledger.identity != scope.identity
            or self._arbiter.has_pending_operations and not allow_pending
        ):
            raise ProtocolError("CAPTURE manager metadata stop is unavailable")

    def submit_capture_manager_metadata(
        self, metadata_plan: CaptureManagerMetadataPlan,
    ) -> ExecutionTicket:
        """Evaluate one private manager proof or bounded schema on this stop."""

        if not isinstance(
            metadata_plan,
            (CaptureManagerProbePlan, CaptureTableSchemaPlan, CaptureSelectedTableSchemaPlan),
        ):
            raise TypeError("CAPTURE manager metadata plan is required")
        with self._lock:
            scope = metadata_plan.scope
            self._require_capture_manager_metadata_ready_locked(scope)
            route = self._capture_route
            ledger = self._capture_evaluation_ledger
            assert route is not None and ledger is not None
            receipt_id = f"manager-metadata-{uuid4().hex}"

            def check_current() -> None:
                with self._lock:
                    if (
                        self._capture_evaluation_ledger is not ledger
                        or self._capture_route != route
                    ):
                        raise ProtocolError("CAPTURE manager metadata fence changed")
                    self._require_capture_manager_metadata_ready_locked(
                        scope, allow_pending=True,
                    )

            worker_plan = self._capture_private_data_plane.manager_metadata_plan(
                metadata_plan, ledger, receipt_id, check_current=check_current,
            )

            def publish(value: object) -> object:
                ledger.complete(receipt_id)
                return value

            ledger.begin(receipt_id, CaptureEvaluationKind.INSPECTION)
            def admitted(_ticket: ExecutionTicket) -> None:
                self._preparation_revision += 1

            ticket = self._submit_direct_ticket(
                route, worker_plan, finalizer=publish,
                on_admitted=admitted,
                on_pre_effect_cancel=lambda: ledger.discard_unstarted(receipt_id),
            )
            Thread(
                target=_observe_capture_ticket,
                args=(ticket, ledger, receipt_id),
                name="onec-capture-manager-metadata-observer",
                daemon=True,
            ).start()
            return ticket

    def submit_completion_helper(
        self, completion_plan: CompletionFieldsPlan,
    ) -> ExecutionTicket:
        """Read a private field-name schema on the exact stopped route.

        The namespace and Worker snapshots are rechecked on the arbiter
        worker before breakpoint shielding or evaluation. A caller wait may
        expire without changing this ticket's remote ownership.
        """

        if not isinstance(completion_plan, CompletionFieldsPlan):
            raise TypeError("completion helper plan is required")
        with self._lock:
            if self._continuation_admission is not None or self._resume_in_flight():
                raise ProtocolError("CAPTURE continuation prevents completion")
            selected = self._value_route_snapshot_locked()
            if selected is None:
                raise ProtocolError("Completion requires a confirmed stopped route")
            route = (
                selected.route if isinstance(selected, MainIdleTargetFence)
                else self._capture_route
            )
            assert route is not None
            ledger: CaptureEvaluationLedger | None = None
            receipt_id: str | None = None
            if isinstance(selected, CaptureScope):
                ledger = self._capture_evaluation_ledger
                if (
                    not selected.published
                    or selected.kernel_stack_level is None
                    or selected.inspection_target_id != selected.identity.target_id
                    or self.main_operation is None
                    or self.main_operation.pending_stop is not selected.stop
                    or ledger is None
                    or ledger.identity != selected.identity
                ):
                    raise ProtocolError("Completion CAPTURE fence is unavailable")
                receipt_id = f"completion-{uuid4().hex}"

            def worker_plan(
                port: SessionPort,
            ) -> Settlement | ReadyForPolicy | ConfirmedFailure:
                try:
                    completion_plan.validate_current()
                except Exception as error:
                    if ledger is not None:
                        assert receipt_id is not None
                        ledger.fail(receipt_id, "CAPTURE completion preparation failed")
                        return ConfirmedFailure(error)
                    raise
                with self._lock:
                    current = self._value_route_snapshot_locked(allow_pending=True)
                    if (
                        self._continuation_admission is not None
                        or self._resume_in_flight()
                        or self._arbiter.current_route != route
                        or (
                            current != selected
                            if isinstance(selected, MainIdleTargetFence)
                            else current is not selected
                        )
                    ):
                        raise ProtocolError("Completion stopped-route fence changed")
                    if isinstance(selected, CaptureScope) and (
                        not selected.published
                        or selected.kernel_stack_level is None
                        or selected.inspection_target_id != selected.identity.target_id
                        or self.main_operation is None
                        or self.main_operation.pending_stop is not selected.stop
                        or self._capture_evaluation_ledger is not ledger
                    ):
                        raise ProtocolError("Completion CAPTURE fence changed")

                self._shield_capture_workspace(port)
                if isinstance(selected, MainIdleTargetFence):
                    expression = completion_plan.expression
                    stack_level = 0
                    target = selected.target
                else:
                    expression = build_live_current_capture_call(
                        completion_plan.instruction
                        + "\nРезультатИнструкции = Результат;"
                    )
                    stack_level = selected.kernel_stack_level
                    target = selected.identity.target_id
                assert stack_level is not None
                try:
                    pending = port.start_evaluation(
                        expression,
                        max_text_size=completion_plan.max_text_size,
                        stack_level=stack_level,
                        timeout_s=30.0,
                    )
                    if pending.target_id != target:
                        raise OutcomeUnknown(
                            "Completion evaluation belongs to another target"
                        )
                    result = wait_for_pending_result(port, pending)
                except (OutcomeUnknown, EvaluationSuspended):
                    raise
                except BaseException as error:
                    raise CaptureOperationRepairRequired("workspace_restore") from error
                try:
                    self._restore_capture_workspace(port)
                except BaseException as error:
                    raise CaptureOperationRepairRequired("workspace_restore") from error
                try:
                    fields = completion_plan.accept_result(result)
                except Exception as error:
                    if ledger is not None:
                        assert receipt_id is not None
                        ledger.fail(receipt_id, "CAPTURE completion helper failed")
                        return ConfirmedFailure(error)
                    raise
                return (
                    ReadyForPolicy(fields)
                    if ledger is not None else Settlement(fields)
                )

            def publish(fields: object) -> object:
                assert ledger is not None and receipt_id is not None
                ledger.complete(receipt_id)
                return fields

            if ledger is not None:
                assert receipt_id is not None
                ledger.begin(receipt_id, CaptureEvaluationKind.MATERIALIZATION_HELPER)
            def admitted(_ticket: ExecutionTicket) -> None:
                self._preparation_revision += 1

            def discard_unstarted() -> None:
                if ledger is not None:
                    assert receipt_id is not None
                    ledger.discard_unstarted(receipt_id)

            ticket = self._submit_direct_ticket(
                route, worker_plan,
                finalizer=publish if ledger is not None else None,
                on_admitted=admitted,
                on_pre_effect_cancel=discard_unstarted,
            )
            if ledger is not None:
                assert receipt_id is not None
                Thread(
                    target=_observe_capture_ticket,
                    args=(ticket, ledger, receipt_id),
                    name="onec-capture-completion-observer",
                    daemon=True,
                ).start()
            return ticket

    def submit_capture_materialization(
        self,
        transfer_plan: CaptureMaterializationPlan | CaptureSelectedTableTransferRequest,
        *, _before_first_effect: Callable[[], None] | None = None,
    ) -> ExecutionTicket:
        """Execute one private value transfer inside the current stop."""

        with self._lock:
            if self._resume_in_flight():
                raise ProtocolError("CAPTURE resume has already been admitted")
            scope = self.capture_scope
            operation = self.main_operation
            route = self._capture_route
            if (
                scope is None
                or scope.context_state is not CaptureContextState.READY
                or operation is None
                or operation.phase is not MainPhase.SUSPENDED_CAPTURE
                or route is None
            ):
                raise ProtocolError("No ready CAPTURE stop is available")
            if isinstance(transfer_plan, CaptureSelectedTableTransferRequest):
                if transfer_plan.scope is not scope:
                    raise ProtocolError("CAPTURE selected table scope is stale")
                self._require_capture_manager_metadata_ready_locked(scope)

            ledger = self._capture_evaluation_ledger
            if ledger is None or ledger.identity != scope.identity:
                raise ProtocolError("CAPTURE evaluation ledger is unavailable")
            receipt_id = f"materialization-{uuid4().hex}"

            def require_descriptor(
                handle: str, selected_scope: CaptureScope,
            ) -> CaptureSelectedTableDescriptor:
                return self.require_capture_table_descriptor(
                    handle, selected_scope, allow_pending=True,
                )

            plan = self._capture_private_data_plane.materialization_plan(
                scope, transfer_plan, ledger, receipt_id,
                runtime_generation=self._generation,
                require_descriptor=require_descriptor,
                before_first_effect=_before_first_effect,
            )

            def publish(payload: object) -> object:
                # Bytes stay private; the public CAPTURE ledger records only
                # that this helper completed after its remote capabilities
                # and mandatory cleanup were retired.
                ledger.complete(receipt_id)
                return payload

            ledger.begin(receipt_id, CaptureEvaluationKind.MATERIALIZATION_HELPER)
            def admitted(_ticket: ExecutionTicket) -> None:
                self._preparation_revision += 1

            ticket = self._submit_direct_ticket(
                route, plan, finalizer=publish,
                on_admitted=admitted,
                on_pre_effect_cancel=lambda: ledger.discard_unstarted(receipt_id),
            )
            Thread(
                target=_observe_capture_ticket,
                args=(ticket, ledger, receipt_id),
                name="onec-capture-outcome-observer",
                daemon=True,
            ).start()
            return ticket

    def submit_capture_cleanup_retry(self, key: str) -> ExecutionTicket:
        """Retry a confirmed private-key deletion in the same CAPTURE stop."""

        with self._lock:
            if self._resume_in_flight():
                raise ProtocolError("CAPTURE resume has already been admitted")
            scope = self.capture_scope
            operation = self.main_operation
            route = self._capture_route
            if (
                scope is None
                or scope.context_state is not CaptureContextState.READY
                or operation is None
                or operation.phase is not MainPhase.SUSPENDED_CAPTURE
                or route is None
            ):
                raise ProtocolError("No ready CAPTURE stop is available")
            if not any(
                debt.key == key and debt.can_retry_delete
                for debt in scope.temporary_cleanup_debts
            ):
                raise ProtocolError("No confirmed CAPTURE cleanup failure can be retried")

            plan = self._capture_private_data_plane.cleanup_retry_plan(scope, key)

            def admitted(_ticket: ExecutionTicket) -> None:
                self._preparation_revision += 1

            return self._submit_direct_ticket(route, plan, on_admitted=admitted)

    def _resume_in_flight(self) -> bool:
        ticket = self._resume_ticket
        if ticket is None:
            return False
        if ticket.status().settled:
            self._resume_ticket = None
            return False
        return True

    def submit_resume_debug_stop(self) -> ExecutionTicket:
        """Continue the current user breakpoint in the same MAIN command."""

        with self._lock:
            operation = self.main_operation
            if (
                operation is None
                or operation.phase is not MainPhase.SUSPENDED_USER
                or operation.pending_stop is None
                or self.capture_scope is not None
            ):
                raise ProtocolError("No user breakpoint can be resumed")
            route = self._arbiter.current_route

            def plan(port: SessionPort) -> Settlement | ReadyForPolicy:
                try:
                    stop = self._main_executor.resume(operation, port=port)
                    outcome = self._route_stop(port, operation, stop)
                    if operation.settler is None:
                        return outcome
                    return ReadyForPolicy(
                        outcome.value, next_route=outcome.next_route
                    )
                except BaseException:
                    if operation.phase is MainPhase.UNKNOWN:
                        self._retain_main_worker_lease(operation, port)
                    raise

            def admitted(ticket: ExecutionTicket) -> None:
                self._main_stop_ticket = ticket
                self._preparation_revision += 1

            return self._submit_direct_ticket(
                route, plan, finalizer=operation.settler,
                on_admitted=admitted,
            )

    def _route_stop(
        self, port: SessionPort, operation: MainOperation, stop: StopEvent
    ) -> Settlement:
        routes = self._breakpoint_routes
        worker_locations = (
            () if routes is None
            else routes.worker_owner.confirmed_snapshot.worker_slots
        )
        reason = classify_stop(
            stop, self._registry, worker_locations=worker_locations,
        ).reason
        if reason is StopReason.MAIN_SERVICE:
            decoded_error: list[str] = []
            lease = self._main_worker_leases.get(operation.command_id)
            try:
                try:
                    completion = read_main_completion(
                        port, operation,
                        message_collector_key=operation.message_collector_key,
                        on_error_decoded=decoded_error.append,
                    )
                except (ProtocolError, BslExecutionError):
                    if (
                        operation.phase is not MainPhase.COMPLETED
                        or self._route_settlement_service() is None
                    ):
                        raise
                    from onec_runtime.execution.reply_publication import (
                        MainConfirmedDecodeFailure,
                    )

                    remote_error = decoded_error[0] if decoded_error else ""
                    manifest_sha256, artifacts = (
                        self._worker_diagnostic_evidence(lease)
                        if remote_error else (None, ())
                    )
                    return Settlement(MainConfirmedDecodeFailure(
                        operation,
                        remote_error=remote_error,
                        pinned_manifest_sha256=manifest_sha256,
                        pinned_artifacts=artifacts,
                    ))
                operation.complete(completion)
                manifest_sha256, artifacts = (
                    self._worker_diagnostic_evidence(lease)
                    if completion.error else (None, ())
                )
                return Settlement(
                    MainYield(
                        MainYieldKind.COMPLETED,
                        operation,
                        completion=completion,
                        pinned_manifest_sha256=manifest_sha256,
                        pinned_artifacts=artifacts,
                    )
                )
            finally:
                # The matching command ID terminalizes MAIN before result or
                # message decoding. Its pin still needs a child cleanup ticket.
                if operation.terminal:
                    self._schedule_main_worker_lease_release(operation, port)
        if reason is StopReason.CAPTURE:
            operation.stopped(stop, MainPhase.SUSPENDED_CAPTURE)
            with self._lock:
                self._stop_sequence += 1
                scope = CaptureScope.from_stop(
                    self._generation,
                    operation.command_id,
                    stop,
                    self._stop_sequence,
                )
                self.capture_scope = scope
                capture_route = self._next_route(f"capture-{self._stop_sequence}")
                self._capture_route = capture_route
            port.handoff_route(capture_route)
            try:
                self._capture_executor.open_scope(
                    scope, port=CaptureSetupAdapter(port)
                )
            except (BslExecutionError, ProtocolError) as error:
                scope.fail_setup(error)
                raise
            except BaseException as error:
                scope.note_setup_uncertain(error)
                raise
            scope.mark_ready()
            with self._lock:
                if self.capture_scope is scope:
                    self._capture_evaluation_ledger = CaptureEvaluationLedger(
                        scope,
                        is_current=(
                            lambda captured=scope:
                            self._capture_view_scope_is_current(captured)
                        ),
                    )
            return Settlement(MainYield(MainYieldKind.CAPTURE, operation, scope=scope))
        phase = MainPhase.SUSPENDED_USER if reason is StopReason.USER_BREAKPOINT else MainPhase.UNKNOWN
        operation.stopped(stop, phase)
        return Settlement(MainYield(MainYieldKind.DEBUG_STOP, operation, stop=stop))

    def _next_route(self, context_id: str) -> RouteToken:
        current = self._arbiter.current_route
        return RouteToken(current.incarnation, current.epoch + 1, 0, context_id)


def _observe_capture_ticket(
    ticket: ExecutionTicket,
    ledger: CaptureEvaluationLedger,
    receipt_id: str,
) -> None:
    """Mirror arbiter terminal or unknown evidence into a public local wait.

    This observer does no RDBG work. At most one CAPTURE cell can be active in
    a scope, and the thread exits as soon as its ticket is unknown or settled.
    Reconciliation still belongs to the original arbiter ticket.
    """

    try:
        if ticket.wait_unknown():
            ledger.mark_unknown(
                receipt_id,
                CaptureFailureDiagnostic(
                    "outcome_unknown",
                    "CAPTURE evaluation outcome is not yet confirmed",
                    "Wait for reconciliation before sending another CAPTURE command",
                ),
            )
        else:
            try:
                ticket.wait_settled(0)
            except BaseException:
                # A confirmed pre-effect rejection may bypass the executor's
                # result policy. Its public record still has to retire, with
                # no private exception text copied into the ledger.
                ledger.fail(receipt_id, "CAPTURE evaluation failed")
    except (ProtocolError, StaleCaptureError):
        # A confirmed reconciliation or scope replacement can win this local
        # notification race. Neither permits reviving an older result.
        return
