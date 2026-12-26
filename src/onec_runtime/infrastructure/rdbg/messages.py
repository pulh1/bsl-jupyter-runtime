"""Outcomes and immutable wire data for one RDBG exchange."""

from dataclasses import dataclass, field
from uuid import UUID

from onec_runtime.rdbg.models import DebugTarget, StopEvent, TargetId


@dataclass(frozen=True, slots=True)
class NotSent:
    """Local preparation failed before transport entry."""

    reason: str


@dataclass(frozen=True, slots=True)
class Rejected:
    """The debugger explicitly rejected the request."""

    reason: str


@dataclass(frozen=True, slots=True)
class NoUsableReply:
    """Delivery or its effect cannot be established from the response."""

    reason: str


@dataclass(frozen=True, slots=True)
class Reply[T]:
    """An immediate reply decoded by the operation-specific codec."""

    value: T = field(repr=False)


type Exchange[T] = NotSent | Rejected | NoUsableReply | Reply[T]


@dataclass(frozen=True, slots=True)
class Registry:
    """Keep native identities for terminateDbgTarget from this exact snapshot."""

    targets: tuple[DebugTarget, ...]
    payload: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class Expression:
    """Only the originator knows whether to read a value or local variables."""

    result_id: UUID
    target_id: TargetId | None
    payload: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class TargetEnded:
    """The debugger reported the end of this target."""

    target_id: TargetId


type Event = DebugTarget | StopEvent | Expression | TargetEnded


def same_target(left: TargetId, right: TargetId) -> bool:
    """Compare the identity coordinates present in both wire addresses."""
    return (
        left.id == right.id
        and left.infobase_alias.casefold() == right.infobase_alias.casefold()
        and all(a is None or b is None or a == b for a, b in (
            (left.seance_id, right.seance_id),
            (left.seance_no, right.seance_no),
            (left.infobase_instance_id, right.infobase_instance_id),
        ))
    )
