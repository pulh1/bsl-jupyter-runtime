"""Ownership of physical frame selections during one continuously controlled main loop."""
from dataclasses import dataclass
from uuid import UUID, uuid4


class AccessDenied(RuntimeError):
    """The required binding is absent or no longer belongs to this execution."""


@dataclass(frozen=True, slots=True)
class StopRef:
    """One confirmed stop in a live execution session."""

    session: UUID
    ordinal: int


@dataclass(frozen=True, slots=True)
class FrameRef:
    """A frame of a specific stop, retaining its physical index."""

    stop: StopRef
    level: int


@dataclass(frozen=True, slots=True)
class _Selection:
    stop: StopRef
    levels: frozenset[int]
    service: int
    origin: int | None


class FrameBindings:
    """Domain state for a verified service loop and its temporary capture stops."""

    def __init__(self):
        self.session = uuid4()
        self._ordinal = 0
        self._target: UUID | None = None
        self._selection: _Selection | None = None
        self._main: int | None = None
        self._lost = False

    @property
    def current(self) -> StopRef | None:
        """Return the confirmed accessible stop, if any."""
        return self._selection.stop if self._selection else None

    @property
    def target(self) -> UUID | None:
        """Return the target bound to the original loop."""
        return self._target

    def _select(self, target: UUID, levels: tuple[int, ...], service: int,
                origin: int | None) -> StopRef:
        if self._lost or self._target not in (None, target):
            raise AccessDenied("Service loop identity lost")
        if (service not in levels or (origin is not None and origin not in levels)
                or any(level < 0 for level in levels)):
            raise AccessDenied("Requested frame is absent")
        self._target = target
        self._ordinal += 1
        ref = StopRef(self.session, self._ordinal)
        self._selection = _Selection(ref, frozenset(levels), service, origin)
        return ref

    def open_service(self, target: UUID, levels: tuple[int, ...], service: int) -> StopRef:
        """Register a confirmed service stop after opening or settling MAIN."""
        ref = self._select(target, levels, service, None)
        self._main = None
        return ref

    def start_main(self, main_id: int) -> None:
        """Bind the operation whose identity must be observed on subsequent captures."""
        if self._main is not None or not self.current:
            raise AccessDenied("MAIN requires a free service stop")
        self._main = main_id

    def open_capture(self, target: UUID, levels: tuple[int, ...], origin: int,
                     service: int, *, main_id: int) -> StopRef:
        """Register verified execution and value frames of the same MAIN."""
        if self._main is None or self._main != main_id:
            raise AccessDenied("Capture belongs to a different MAIN")
        return self._select(target, levels, service, origin)

    def invalidate(self, target: UUID | None = None) -> None:
        """Revoke access on loss of this target or an unscoped event gap."""
        if target is None or target == self._target:
            self._selection = None
            self._lost = True

    def resolve(self, ref: FrameRef) -> tuple[UUID, int]:
        """Resolve only a known level of the current stop."""
        if (self._selection is None or self._target is None
                or ref.stop != self._selection.stop or ref.level not in self._selection.levels):
            raise AccessDenied("Frame is unavailable")
        return self._target, ref.level

    def selected(self, stop: StopRef, *, origin: bool = False) -> tuple[UUID, int]:
        """Choose the service frame or the original frame of a captured variable."""
        view = self._selection
        if view is None or view.stop != stop or self._target is None:
            raise AccessDenied("Stop is unavailable")
        level = view.origin if origin else view.service
        if level is None:
            raise AccessDenied("No capture origin")
        return self._target, level

    def suspend(self, ref: StopRef) -> _Selection:
        """Block the old stop before any possible Continue dispatch."""
        if not self._selection or self._selection.stop != ref:
            raise AccessDenied("Stop is unavailable")
        previous = self._selection
        self._selection = None
        return previous

    def restore_unmoved(self, previous: _Selection) -> None:
        """Restore only when dispatch had no effect and no event invalidated the stop."""
        if not self._lost and previous.stop == StopRef(self.session, self._ordinal):
            self._selection = previous
