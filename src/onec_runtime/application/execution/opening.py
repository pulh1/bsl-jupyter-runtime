"""Verify launch ownership at the first managed-client stop."""

from dataclasses import dataclass, replace

from onec_runtime.application.debugger.models import (
    Arrival, Binding, Completed, Diagnostic, EvalOptions, Gap, Lost, Observation,
    Scalar, Skipped, Stopped,
)
from onec_runtime.application.debugger.ports import DebuggerBootstrapPort, DebuggerPort


@dataclass(frozen=True, slots=True)
class OpeningFailure:
    """A failed launch check leaves only the owned debugger resources to release."""

    reason: Diagnostic
    observations: tuple[Observation, ...] = ()


def verify_and_bind(
    debugger: DebuggerPort,
    bootstrap: DebuggerBootstrapPort,
    arrival: Arrival,
    launch_token: str | None,
) -> Binding | OpeningFailure:
    """Use a launch token on a shared debugger. An isolated File launch passes None."""
    if not isinstance(arrival.stop, Completed):
        return OpeningFailure(arrival.stop.reason, arrival.observations)
    if any(
        not isinstance(link.first_break, (Skipped, Completed))
        or not isinstance(link.link, Completed)
        or not isinstance(link.points, Completed)
        for link in arrival.attachments
    ):
        return OpeningFailure(Diagnostic("attachment_failed"), arrival.observations)

    stop = arrival.stop.value
    observed = arrival.observations
    if launch_token is not None:
        if not launch_token or not stop.frames:
            return OpeningFailure(Diagnostic("launch_unverified"), observed)
        check = debugger.evaluate(stop.frames[0].address, "ПараметрЗапуска", EvalOptions())
        observed += check.observations
        if any(
            isinstance(event, Gap)
            or (isinstance(event, Lost) and event.target == stop.target)
            or (isinstance(event, Stopped) and event.stop.target == stop.target)
            for event in check.observations
        ):
            return OpeningFailure(Diagnostic("launch_stop_lost"), observed)
        if not isinstance(check.result, Completed):
            return OpeningFailure(check.result.reason, observed)
        value = check.result.value
        if (
            not isinstance(value, Scalar) or value.value.type_name != "Строка"
            or value.value.presentation not in (launch_token, f'"{launch_token}"')
        ):
            return OpeningFailure(Diagnostic("launch_unverified"), observed)

    binding = bootstrap.bind_client(stop.target)
    return replace(binding, observations=observed + binding.observations)
