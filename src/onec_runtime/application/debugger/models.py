"""Immutable logical debugger outcomes. Correlation data stays inside the adapter."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID

type TargetRef = UUID


@dataclass(frozen=True, slots=True)
class FrameAddress:
    """A physical stack level in one live target."""

    target: TargetRef
    level: int


@dataclass(frozen=True, slots=True)
class ModuleAddress:
    """Module identity with any extension coordinates."""

    module_type: str
    url: str
    object_id: UUID
    property_id: UUID
    extension_name: str = ''
    ext_id: int = 0


@dataclass(frozen=True, slots=True)
class SourcePoint:
    """A physical source position in a module."""

    module: ModuleAddress
    line: int


@dataclass(frozen=True, slots=True)
class Frame:
    """A frame retaining its original stack index."""

    address: FrameAddress
    location: SourcePoint


@dataclass(frozen=True, slots=True)
class Diagnostic:
    """A bounded failure category and safe public description."""

    kind: str
    message: str = ''


@dataclass(frozen=True, slots=True)
class Stop:
    """A physical stop observed on a target."""

    target: TargetRef
    reason: str
    frames: tuple[Frame, ...]
    error: Diagnostic | None = None
    by_breakpoint: bool | None = None
    suspended_by_other: bool | None = None


@dataclass(frozen=True, slots=True)
class Stopped:
    """An additional observed stop without authority to use its frame."""

    stop: Stop


@dataclass(frozen=True, slots=True)
class Discovered:
    """A newly observed target."""

    target: TargetRef


@dataclass(frozen=True, slots=True)
class Lost:
    """A target whose binding has been lost."""

    target: TargetRef


@dataclass(frozen=True, slots=True)
class Gap:
    """Unrecoverable loss of event continuity."""


@dataclass(frozen=True, slots=True)
class Exact:
    """Expect this precise target."""

    target: TargetRef


@dataclass(frozen=True, slots=True)
class Related:
    """Select targets of one kind in the confirmed session of a known target."""

    source: TargetRef
    kind: str


@dataclass(frozen=True, slots=True)
class Only:
    """Expect the only target of this kind on an isolated debugger."""

    kind: str


@dataclass(frozen=True, slots=True)
class New:
    """Require a unique new target relative to a pre-launch registry."""

    kind: str


@dataclass(frozen=True, slots=True)
class NotSent:
    """The operation never entered transport."""

    reason: Diagnostic


@dataclass(frozen=True, slots=True)
class Rejected:
    """A proven refusal without the requested effect."""

    reason: Diagnostic


@dataclass(frozen=True, slots=True)
class Unknown:
    """The requested effect is possible but unconfirmed."""

    reason: Diagnostic


@dataclass(frozen=True, slots=True)
class Completed[T]:
    """The returned operation result, including evaluation errors."""

    value: T


@dataclass(frozen=True, slots=True)
class Skipped:
    """An unnecessary or unreached step."""


type FirstTarget = Only | New
type Selection = Exact | Related
type Observation = Stopped | Discovered | Lost | Gap
type Result[T] = NotSent | Rejected | Completed[T] | Unknown
type Step[T] = Skipped | Result[T]


@dataclass(frozen=True, slots=True)
class Outcome[T]:
    """One final result with independent observations in receive order."""

    result: Result[T]
    observations: tuple[Observation, ...] = ()


@dataclass(frozen=True, slots=True)
class EvalOptions:
    """Presentation limit and optional collection window."""

    max_text_size: int = 307_200
    start_index: int | None = None
    page_size: int = 2400


@dataclass(frozen=True, slots=True)
class ValuePath:
    """An address relative to a variable in the selected frame."""

    root: str
    elements: tuple[str | int, ...] = ()


@dataclass(frozen=True, slots=True)
class Value:
    """Raw scalar fields preserved for the consumer's type conversion."""

    type_name: str
    presentation: str = field(default='', repr=False)
    value_string: str = field(default='', repr=False)
    value_decimal: str = field(default='', repr=False)
    value_date_time: str = field(default='', repr=False)
    value_boolean: bool | None = field(default=None, repr=False)
    type_code: int | None = None
    collection_size: int | None = None


@dataclass(frozen=True, slots=True)
class Scalar:
    """A single evaluated value."""

    value: Value


@dataclass(frozen=True, slots=True)
class Row:
    """An indexed collection row with named fields."""

    index: int
    cells: tuple[tuple[str, Value], ...]


@dataclass(frozen=True, slots=True)
class Page:
    """A collection window and its total size when known."""

    rows: tuple[Row, ...]
    total: int | None = None


@dataclass(frozen=True, slots=True)
class Variable:
    """Description of a frame variable."""

    name: str
    type_name: str
    presentation: str = field(repr=False)
    collection_size: int | None = None


@dataclass(frozen=True, slots=True)
class Variables:
    """A complete set of returned local variables, possibly empty."""

    variables: tuple[Variable, ...]


@dataclass(frozen=True, slots=True)
class EvaluationError:
    """Confirmed expression failure with no rollback implication."""

    error: Diagnostic


@dataclass(frozen=True, slots=True)
class WriteError:
    """Reported write failure. Effects of the expression may remain."""

    error: Diagnostic


@dataclass(frozen=True, slots=True)
class Written:
    """A confirmed write."""


@dataclass(frozen=True, slots=True)
class Installed:
    """Confirmed installation of the requested breakpoint set."""


@dataclass(frozen=True, slots=True)
class Acknowledged:
    """Acknowledgement of a single Continue request."""


@dataclass(frozen=True, slots=True)
class Registered:
    """Debugger interface registration accepted."""


@dataclass(frozen=True, slots=True)
class Applied:
    """Settings accepted."""


@dataclass(frozen=True, slots=True)
class Verified:
    """Successful registration or registry probe."""


@dataclass(frozen=True, slots=True)
class Cleared:
    """Initial break setting cleared."""


@dataclass(frozen=True, slots=True)
class Attached:
    """Target attachment confirmed."""


@dataclass(frozen=True, slots=True)
class Accepted:
    """Termination accepted, pending verification."""


@dataclass(frozen=True, slots=True)
class Detached:
    """Binding or interface removed."""


type Evaluation = Scalar | Page | EvaluationError
type Locals = Variables | EvaluationError
type Write = Written | WriteError


class End(StrEnum):
    """Reason the logical continuation finished."""

    STOPPED = "stopped"
    NOT_SENT = "not_sent"
    REJECTED = "rejected"
    INTERRUPTED = "interrupted"
    LOST = "lost"
    TARGET_ENDED = "target_ended"
    OPENING_TIMEOUT = "opening_timeout"


class Presence(StrEnum):
    """Visibility of the bound session in a verified registry."""

    ABSENT = "absent"
    PRESENT = "present"
    UNVERIFIED = "unverified"


@dataclass(frozen=True, slots=True)
class Attachment:
    """Separate breakpoint, link and installation evidence for one target."""

    target: TargetRef
    first_break: Step[Cleared]
    link: Step[Attached]
    points: Step[Installed]


@dataclass(frozen=True, slots=True)
class Continuation:
    """One Continue attempt and a separately established stop."""

    step: Result[Acknowledged]
    stop: Stop | None
    observations: tuple[Observation, ...] = ()
    end: End = field(kw_only=True)


@dataclass(frozen=True, slots=True)
class Preparation:
    """Opening effects that may need cleanup after a later failure."""

    ui: Step[Registered]
    baseline: Step[Verified]
    settings: Step[Applied]
    auto: Step[Applied]
    points: Step[Installed]
    check: Step[Verified]
    observations: tuple[Observation, ...] = ()
    blocked: Diagnostic | None = None


@dataclass(frozen=True, slots=True)
class Arrival:
    """Initial client stop without a Continue."""

    stop: Result[Stop]
    attachments: tuple[Attachment, ...] = ()
    observations: tuple[Observation, ...] = ()


@dataclass(frozen=True, slots=True)
class Transition:
    """Discovery and setup evidence on both sides of a single Continue."""

    auto: Step[Applied]
    registry: Step[Verified]
    attachments: tuple[Attachment, ...]
    continuation: Continuation


@dataclass(frozen=True, slots=True)
class Termination:
    """Termination requests and independent verification of target absence."""

    requests: tuple[tuple[TargetRef, Result[Accepted]], ...]
    presence: Presence
    observations: tuple[Observation, ...] = ()


@dataclass(frozen=True, slots=True)
class Disconnection:
    """Separate interface and target cleanup outcomes."""

    targets: tuple[tuple[TargetRef, Step[Detached]], ...]
    ui: Step[Detached]
    observations: tuple[Observation, ...] = ()
