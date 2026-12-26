"""One method owns exactly one request and its immediate response."""

from collections.abc import Callable
from functools import partial
from math import isfinite
from uuid import UUID
from xml.etree.ElementTree import ParseError

import httpx

from onec_runtime.errors import ProtocolError
import onec_runtime.rdbg.xml_codec as requests
from onec_runtime.rdbg.models import (
    DebugTarget,
    EvaluationResult,
    LocalVariablesResult,
    ModifyResult,
    ModuleLocation,
    TargetId,
)

from . import xml_codec as codec
from .messages import Event, Exchange, NoUsableReply, NotSent, Registry, Rejected, Reply
from .transport import HttpFailure, RdbgTransport


class RdbgClient:
    """Map each debugger request to one typed HTTP exchange."""

    def __init__(
        self,
        transport: RdbgTransport,
        alias: str,
        ui_id: UUID,
        *,
        timeout_s: float = 60.0,
        admit: Callable[[], bool] | None = None,
    ) -> None:
        self._transport = transport
        self.alias = alias
        self.ui_id = ui_id
        self.timeout_s = timeout_s
        self.admit = admit

    def _exchange[T](
        self,
        command: str,
        build: Callable[[], bytes],
        decode: Callable[[bytes], T],
        timeout_s: float | None,
    ) -> Exchange[T]:
        budget = self.timeout_s if timeout_s is None else min(timeout_s, self.timeout_s)
        if budget <= 0 or not isfinite(budget):
            return NotSent("Invalid or expired exchange timeout")
        try:
            payload = build()
        except (ValueError, ProtocolError, ParseError):
            return NotSent("Invalid RDBG request")
        if self.admit is not None and not self.admit():
            return NotSent("Dispatch denied")
        try:
            response = self._transport.exchange(command, payload, budget)
        except HttpFailure as failure:
            if command == "detachDebugUI" and failure.status == 400:
                if codec.ui_absent(failure.payload):
                    return Reply(None)
            return NoUsableReply(f"RDBG HTTP {failure.status}")
        except (TimeoutError, httpx.TimeoutException):
            return NoUsableReply("RDBG timeout")
        except (OSError, httpx.HTTPError):
            return NoUsableReply("RDBG transport failure")
        try:
            return Reply(decode(response))
        except codec.RequestRejected:
            return Rejected("Request rejected by debugger")
        except (ValueError, LookupError, ProtocolError, ParseError):
            return NoUsableReply("Invalid RDBG response")

    def attach_ui(self, *, timeout_s: float | None = None) -> Exchange[None]:
        """Register this debugger UI with the infobase."""
        return self._exchange(
            "attachDebugUI", partial(requests.build_attach_request, self.alias, self.ui_id),
            codec.acknowledgement, timeout_s,
        )

    def init(self, break_on_next: bool = True, *, timeout_s: float | None = None) -> Exchange[None]:
        """Initialize the break policy for the UI."""
        return self._exchange(
            "initSettings",
            partial(requests.build_init_settings_request, self.alias, self.ui_id,
                    break_on_next=break_on_next),
            codec.acknowledgement, timeout_s,
        )

    def auto_attach(
        self, target_types: tuple[str, ...], *, timeout_s: float | None = None
    ) -> Exchange[None]:
        """Select target types for automatic attachment."""
        return self._exchange(
            "setAutoAttachSettings",
            partial(requests.build_auto_attach_request, self.alias, self.ui_id,
                    target_types=target_types),
            codec.acknowledgement, timeout_s,
        )

    def clear_first_break(self, *, timeout_s: float | None = None) -> Exchange[None]:
        """Clear the request to stop at the next statement."""
        return self._exchange(
            "clearBreakOnNextStatement",
            partial(requests.build_clear_break_request, self.alias, self.ui_id),
            codec.acknowledgement, timeout_s,
        )

    def attach_target(
        self, target: TargetId, attach: bool = True, *, timeout_s: float | None = None
    ) -> Exchange[None]:
        """Attach or detach one addressed debug target."""
        return self._exchange(
            "attachDetachDbgTargets",
            partial(requests.build_attach_target_request, self.alias, self.ui_id,
                    target, attach=attach),
            codec.acknowledgement, timeout_s,
        )

    def targets(self, *, timeout_s: float | None = None) -> Exchange[Registry]:
        """Read the target registry with its native termination identifiers."""
        return self._exchange(
            "getDbgAllTargetStates",
            partial(requests.build_get_targets_request, self.alias, self.ui_id),
            codec.registry, timeout_s,
        )

    def points(
        self, locations: tuple[ModuleLocation, ...], *, timeout_s: float | None = None
    ) -> Exchange[None]:
        """Replace the physical breakpoint set for this UI."""
        return self._exchange(
            "setBreakpoints",
            partial(requests.build_breakpoints_request, self.alias, self.ui_id, locations),
            codec.acknowledgement, timeout_s,
        )

    def step(self, target: TargetId, *, timeout_s: float | None = None) -> Exchange[None]:
        """Request Continue and decode only the immediate acknowledgement."""
        return self._exchange(
            "step", partial(requests.build_step_request, self.alias, self.ui_id, target),
            partial(codec.step, target=target), timeout_s,
        )

    def poll(self, *, timeout_s: float | None = None) -> Exchange[tuple[Event, ...]]:
        """Read one ordered event batch for this UI."""
        return self._exchange("pingDebugUIParams", bytes, codec.events, timeout_s)

    def evaluate(
        self,
        target: TargetId,
        expression: str,
        result_id: UUID,
        *,
        stack_level: int = 0,
        max_text_size: int = 307_200,
        start_index: int | None = None,
        page_size: int = 2400,
        timeout_s: float | None = None,
    ) -> Exchange[EvaluationResult | None]:
        """Submit one expression and decode a direct result when present."""
        build = requests.build_eval_request if start_index is None else partial(
            requests.build_collection_eval_request, start_index=start_index, page_size=page_size
        )
        return self._exchange(
            "evalExpr",
            partial(build, self.alias, self.ui_id, target, expression, result_id,
                    stack_level=stack_level, max_text_size=max_text_size),
            partial(codec.direct, target=target, result_id=result_id, decode=codec.decode_evaluation),
            timeout_s,
        )

    def locals(
        self, target: TargetId, stack_level: int, result_id: UUID,
        *, timeout_s: float | None = None,
    ) -> Exchange[LocalVariablesResult | None]:
        """Request local variables at the given physical stack level."""
        return self._exchange(
            "evalLocalVariables",
            partial(requests.build_local_variables_request, self.alias, self.ui_id,
                    target, stack_level, result_id),
            partial(codec.direct, target=target, result_id=result_id, decode=codec.decode_locals),
            timeout_s,
        )

    def modify(
        self, target: TargetId, variable: str, value_expression: str, result_id: UUID,
        *, stack_level: int = 0, timeout_s: float | None = None,
    ) -> Exchange[ModifyResult]:
        """Submit a single assignment to a supported frame."""
        if stack_level != 0:
            return NotSent("Writing a nonzero stack level is unsupported")
        return self._exchange(
            "modifyValue",
            partial(requests.build_modify_request, self.alias, self.ui_id, target,
                    variable, value_expression, result_id),
            partial(codec.modify, target=target, result_id=result_id), timeout_s,
        )

    def terminate(
        self, target: DebugTarget, registry: Registry, *, timeout_s: float | None = None
    ) -> Exchange[None]:
        """Request termination using the registry that supplied the target."""
        return self._exchange(
            "terminateDbgTarget",
            partial(requests.build_terminate_request, self.alias, self.ui_id,
                    (target.target_id,), registry.payload, target_type=target.target_type),
            codec.acknowledgement, timeout_s,
        )

    def detach_ui(self, *, timeout_s: float | None = None) -> Exchange[None]:
        """Detach this debugger UI."""
        return self._exchange(
            "detachDebugUI", partial(requests.build_detach_request, self.alias, self.ui_id),
            codec.acknowledgement, timeout_s,
        )
