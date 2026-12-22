"""Single writer for a session's generations. Transitions never perform I/O."""
from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from onec_runtime.bsl.compilation.cell.compiled_cell import MethodDecl

from .composition import SelectedModule, WorkerComposition, compose, replace_modules
from .generation import Confirmation, Pin, ReleasePlan, WorkerGeneration, WorkerSnapshot
from .metadata import MetadataSnapshot
from .methods import MethodDelta, merge_methods


class CatalogError(RuntimeError):
    """The current catalog state or the supplied identity prevents the operation."""


@dataclass(frozen=True, slots=True)
class CatalogStatus:
    """State available even while the catalog cannot issue snapshots.

    ``confirmed_root`` is the last root confirmed by the catalog. It can
    change before the new snapshot becomes available. ``attempt_id`` tracks
    publication only, while ``releasing`` indicates an unfinished release.
    """

    attempt_id: UUID | None
    confirmed_root: str | None = field(repr=False)
    releasing: bool


@dataclass(slots=True)
class _Attempt:
    """Reservation of a generation number on one target until publication ends."""

    id: UUID
    number: int
    target: UUID
    confirmed: bool = False


class WorkerCatalog:
    """Own the current Worker snapshot and all independent holds in one session.

    A publication or release reserves the catalog until the caller settles
    its effects. Existing snapshots remain readable during that interval.
    The caller serializes operations and performs all target interaction.
    """

    def __init__(self, session_id: UUID):
        """Start a session at snapshot version zero with no published generation."""
        self.session_id = session_id
        self._current = WorkerSnapshot(0, None, ())
        self._next_number = 1
        self._attempt: _Attempt | None = None
        self._pins: dict[Pin, None] = {}
        self._pin_version = 0
        self._release: ReleasePlan | None = None
        self._handle: object | None = None
        self._api_pin: Pin | None = None
        self._metadata: MetadataSnapshot | None = None

    def accept_metadata(self, facts: MetadataSnapshot) -> None:
        """Record compatible project discoveries independently of publication.

        Raise CatalogError if the new facts invalidate earlier resolutions.
        """
        if self._metadata is not None and not facts.extends(self._metadata):
            raise CatalogError("configuration changed within session")
        self._metadata = facts

    def status(self) -> CatalogStatus:
        """Report the last confirmed root and any operation blocking snapshots."""
        active = self._current.generation
        return CatalogStatus(
            self._attempt.id if self._attempt else None,
            active.root_key if active else None,
            self._release is not None,
        )

    def snapshot(self) -> WorkerSnapshot:
        """Return the current view or raise CatalogError during publication or release."""
        if self._attempt or self._release:
            raise CatalogError("worker transition in progress")
        return self._current

    def plan_methods(
        self, snapshot: WorkerSnapshot, declarations: tuple[MethodDecl, ...],
    ) -> MethodDelta:
        """Compute the changes against the supplied view without reserving the catalog."""
        return merge_methods(snapshot.bindings, declarations)

    def plan_modules(
        self, snapshot: WorkerSnapshot, replacements: tuple[SelectedModule, ...],
    ) -> WorkerComposition:
        """Resolve a proposed module selection using the snapshot's latest method maps.

        A temporary module cannot replace a project revision. Such a request
        raises ValueError for the entire selection.
        """
        return compose(snapshot.bindings, replace_modules(snapshot.modules, replacements))

    def _require_current(self, version: int) -> None:
        if self.snapshot().version != version:
            raise CatalogError("stale worker preparation")

    def rebind(self, version: int, delta: MethodDelta) -> WorkerSnapshot:
        """Apply source-only changes to the current generation and return its view.

        Unchanged bindings reuse the current snapshot. Raise CatalogError for
        a busy catalog, a stale version or a change to executable methods.
        """
        self._require_current(version)
        if delta.changed:
            raise CatalogError("method code change requires publication")
        if self._current.bindings != delta.bindings:
            self._current = WorkerSnapshot(version + 1, self._current.generation, delta.bindings)
        return self._current

    def begin(self, attempt_id: UUID, snapshot_version: int, target: UUID) -> int:
        """Reserve and return a fresh generation number for one publication.

        The catalog must be idle, the snapshot current and the target the same
        as for any active generation. Rejected attempts still consume a number.
        """
        self._require_current(snapshot_version)
        active = self._current.generation
        if active and active.target_id != target:
            raise CatalogError("target changed")
        number = self._next_number
        self._next_number += 1
        self._attempt = _Attempt(attempt_id, number, target)
        return number

    def _pending(self, attempt_id: UUID, *, confirmed: bool = False) -> _Attempt:
        attempt = self._attempt
        if not attempt or attempt.id != attempt_id or attempt.confirmed != confirmed:
            raise CatalogError("unexpected publication transition")
        return attempt

    def retained(self, attempt_id: UUID) -> tuple[WorkerSnapshot, ...]:
        """Return each independently held view once for the pending publication."""
        self._pending(attempt_id)
        return tuple(dict.fromkeys(pin.snapshot for pin in self._pins))

    def retains_previous(self, attempt_id: UUID) -> bool:
        """Return whether any held view needs the outgoing root after the switch."""
        return any(view.generation is self._current.generation for view in self.retained(attempt_id))

    def confirm(self, attempt_id: UUID, confirmation: Confirmation) -> None:
        """Record the confirmed root switch and retire the previous API handle.

        Independent pins survive. Snapshot access stays blocked until
        ``finish`` so the caller can commit the matching breakpoint state.
        """
        attempt = self._pending(attempt_id)
        generation = WorkerGeneration(
            attempt.number, confirmation.composition, confirmation.layout,
            confirmation.root_key, confirmation.manifest_id,
            attempt.target, confirmation.registrations,
        )
        self._current = WorkerSnapshot(
            self._current.version + 1, generation, generation.composition.methods,
        )
        self._handle = self._api_pin = None
        attempt.confirmed = True

    def finish(self, attempt_id: UUID, *, handle: object | None = None) -> WorkerSnapshot:
        """Expose the confirmed snapshot and optionally associate its API handle.

        Only the exact handle supplied here can release the API hold.
        """
        self._pending(attempt_id, confirmed=True)
        if handle is not None:
            self._handle = handle
            self._api_pin = Pin(self._current)
        self._attempt = None
        return self._current

    def reject(self, attempt_id: UUID) -> None:
        """Close an unconfirmed attempt after a proven refusal, preserving the old view."""
        self._pending(attempt_id)
        self._attempt = None

    def retain(self, snapshot: WorkerSnapshot | None = None) -> Pin:
        """Pin the current snapshot or an exact view that is still independently held.

        Raise CatalogError if no generation exists, the catalog is busy or
        the supplied view is no longer available. Each call creates a new pin.
        """
        active = self.snapshot()
        view = snapshot if snapshot is not None else active
        if view.generation is None or (
            view is not active and not any(pin.snapshot is view for pin in self._pins)
        ):
            raise CatalogError("worker snapshot is not available")
        pin = Pin(view)
        self._pins[pin] = None
        self._pin_version += 1
        return pin

    def plan_release_handle(self, handle: object) -> ReleasePlan:
        """Reserve release of the current API hold using its original handle.

        Raise CatalogError for a foreign, superseded or already released handle.
        """
        if self._api_pin is None or handle is not self._handle:
            raise CatalogError("inactive worker handle")
        return self._plan_release(self._api_pin)

    def plan_release(self, pin: Pin) -> ReleasePlan:
        """Reserve release of one independent pin and identify any now-unused root.

        The pin remains held until ``commit_release``. A foreign or previously
        released pin raises CatalogError.
        """
        if pin not in self._pins:
            raise CatalogError("unknown worker pin")
        return self._plan_release(pin)

    def _plan_release(self, pin: Pin) -> ReleasePlan:
        active = self.snapshot()
        remaining = tuple(dict.fromkeys(
            (active, *(other.snapshot for other in self._pins if other is not pin))
        ))
        root = pin.snapshot.generation
        remove = None if any(view.generation is root for view in remaining) else root
        self._release = ReleasePlan(pin, self._pin_version, remaining, remove)
        return self._release

    def commit_release(self, plan: ReleasePlan) -> None:
        """Remove the reserved hold once the caller has settled the required effects.

        Only the outstanding plan object can complete the release.
        """
        if plan is not self._release:
            raise CatalogError("unexpected release plan")
        if plan.pin is self._api_pin:
            self._handle = self._api_pin = None
        else:
            del self._pins[plan.pin]
        self._pin_version += 1
        self._release = None
