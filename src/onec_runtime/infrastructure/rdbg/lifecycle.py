"""The single address table of a live debugger, including retired references."""
from dataclasses import replace
from uuid import UUID, uuid4

from onec_runtime.application.debugger import models as m
from onec_runtime.rdbg.models import DebugTarget, StopEvent, TargetId

from . import conversion, messages as wire


class TargetTable:
    """Keep compatible refinements under one reference and retire conflicts."""

    def __init__(self, alias: str, instance_id: UUID | None):
        self._alias = alias.casefold()
        self._instance_id = instance_id
        self.baseline: set[UUID] = set()
        self._targets: dict[m.TargetRef, DebugTarget] = {}
        self.ended: set[m.TargetRef] = set()
        self._bound: set[m.TargetRef] = set()

    def _refine_instance(self) -> bool:
        """Apply the strongest known instance to every member of this binding."""
        instances = {self.address(ref).infobase_instance_id for ref in self._bound}
        instances.discard(None)
        if len(instances) > 1:
            return False
        if instances:
            self._instance_id = instances.pop()
            for ref in self._bound:
                self._targets[ref] = self._constrained(self.target(ref))
        return True

    def available(self, ref: m.TargetRef) -> bool:
        return ref in self._targets and ref not in self.ended

    def target(self, ref: m.TargetRef) -> DebugTarget:
        return self._targets[ref]

    def _constrained(self, item: DebugTarget) -> DebugTarget:
        address = item.target_id
        if self._instance_id and address.infobase_instance_id is None:
            return replace(item, target_id=replace(address, infobase_instance_id=self._instance_id))
        return item

    @staticmethod
    def _compatible(old: DebugTarget, new: DebugTarget) -> bool:
        return (wire.same_target(old.target_id, new.target_id)
                and (not old.target_type or not new.target_type or old.target_type == new.target_type))

    def remember(self, target: DebugTarget) -> UUID:
        for ref, previous in self._targets.items():
            if ref not in self.ended and self._compatible(previous, target):
                old, new = previous.target_id, target.target_id
                enriched = replace(
                    old,
                    seance_id=old.seance_id or new.seance_id,
                    seance_no=old.seance_no if old.seance_no is not None else new.seance_no,
                    infobase_instance_id=old.infobase_instance_id or new.infobase_instance_id,
                    config_version=old.config_version or new.config_version,
                )
                self._targets[ref] = replace(target if target.target_type else previous,
                                             target_id=enriched)
                return ref
        ref = uuid4()
        self._targets[ref] = target
        return ref

    def address(self, ref: UUID) -> TargetId:
        return self._targets[ref].target_id

    def ingest(self, events: tuple[wire.Event, ...]) -> tuple[m.Observation, ...]:
        observations: list[m.Observation] = []
        # Delay retiring ended references until all events in this batch are addressed.
        ended = set()
        for event in events:
            if isinstance(event, wire.Expression):
                continue
            target = event if isinstance(event, DebugTarget) else DebugTarget(event.target_id, "", "")
            for ref, previous in self._targets.items():
                if (ref not in self.ended and previous.target_id.id == target.target_id.id
                        and not self._compatible(previous, target)):
                    observations.append(m.Lost(ref))
                    self.ended.add(ref)
            ref = self.remember(target)
            if isinstance(event, DebugTarget):
                observations.append(m.Discovered(ref))
            elif isinstance(event, StopEvent):
                observations.append(conversion.stopped(event, ref))
            else:
                ended.add(ref)
                observations.append(m.Lost(ref))
        self.ended.update(ended)
        # Check the complete batch before an Exact stop can be delivered.
        if not self._refine_instance():
            observations.extend(m.Lost(ref) for ref in self._bound if ref not in self.ended)
            self.ended.update(self._bound)
        return tuple(observations)

    def eligible(self, item: DebugTarget, kind: str) -> bool:
        address = item.target_id
        return (
            item.target_type == kind and address.infobase_alias.casefold() == self._alias
            and address.id not in self.baseline
            and (self._instance_id is None or address.infobase_instance_id in (None, self._instance_id))
        )

    def first(self, item: DebugTarget) -> m.TargetRef:
        """Bind the instance constraint even when discovery omitted its ID."""
        ref = self.remember(self._constrained(item))
        self._bound.add(ref)
        self._refine_instance()
        return ref

    def _refresh_source(self, ref: m.TargetRef, registry: tuple[DebugTarget, ...]) -> bool:
        """Resolve the source first, regardless of its order in a registry."""
        source = self.target(ref)
        for item in registry:
            if item.target_id.id == source.target_id.id:
                if ref in self.ended or not self._compatible(source, item):
                    return False
                self.remember(item)
                break
        return self._refine_instance()

    def related(self, selection: m.Related, registry: tuple[DebugTarget, ...] = ()) -> m.TargetRef | None:
        """Resolve the unique live relative, allowing an announcement to precede the registry."""
        if not self._refresh_source(selection.source, registry):
            raise ValueError("conflicting_source")
        address = self.address(selection.source)
        candidates = {}
        # Registry data may lag behind an already received targetStarted.
        for ref, item in self._targets.items():
            if ref not in self.ended and self.eligible(item, selection.kind):
                if item.target_id.seance_id == address.seance_id:
                    candidates[item.target_id.id] = item
        for item in registry:
            key = item.target_id.id
            if key in candidates and not self._compatible(candidates[key], item):
                raise ValueError("conflicting_target")
            if not self.eligible(item, selection.kind) or item.target_id.seance_id != address.seance_id:
                continue
            if any(old.target_id.id == key and (ref in self.ended or not self._compatible(old, item))
                   for ref, old in self._targets.items()):
                raise ValueError("conflicting_target")
            candidates[key] = item
        if len(candidates) > 1:
            raise ValueError("ambiguous_related")
        if not candidates:
            return None
        ref = self.remember(self._constrained(next(iter(candidates.values()))))
        self._bound.add(ref)
        if not self._refine_instance():
            raise ValueError("conflicting_target")
        return ref

    def _classify(self, selection: m.Selection, item: DebugTarget) -> m.Presence:
        """Distinguish a foreign record from insufficient evidence about a known target."""
        ref = selection.target if isinstance(selection, m.Exact) else selection.source
        source = self.target(ref)
        anchor, address = source.target_id, item.target_id
        if isinstance(selection, m.Exact):
            if address.id != anchor.id:
                return m.Presence.ABSENT
        else:
            if address.id == anchor.id or address.id in self.baseline:
                return m.Presence.ABSENT
            if item.target_type != selection.kind or not self.eligible(item, selection.kind) or (
                    address.seance_id and address.seance_id != anchor.seance_id):
                for old in self._targets.values():
                    if (old.target_id.id == address.id and old.target_type == selection.kind
                            and self.eligible(old, selection.kind)
                            and old.target_id.seance_id == anchor.seance_id):
                        return m.Presence.UNVERIFIED
                return m.Presence.ABSENT
        instance = anchor.infobase_instance_id or self._instance_id
        if (not anchor.seance_id or address.seance_id != anchor.seance_id
                or instance and address.infobase_instance_id != instance):
            return m.Presence.UNVERIFIED
        for other in self._targets.values():
            previous = other.target_id
            if address.id != previous.id:
                continue
            if (not self._compatible(other, item)
                    or previous.seance_no is not None and address.seance_no is None
                    or previous.infobase_instance_id and not address.infobase_instance_id):
                return m.Presence.UNVERIFIED
        return m.Presence.PRESENT

    def select(self, selections: tuple[m.Selection, ...], snapshot: wire.Registry) -> list[DebugTarget] | None:
        """Return proven matches, or no decision for a contradictory or partial registry."""
        # Either bound peer can supply the first instance ID. Resolve both
        # before considering additional group members in arbitrary wire order.
        sources = dict.fromkeys(s.target if isinstance(s, m.Exact) else s.source for s in selections)
        for ref in (*sources, *(self._bound - sources.keys())):
            if not self._refresh_source(ref, snapshot.targets):
                return None
        matches = []
        for item in snapshot.targets:
            for selection in selections:
                status = self._classify(selection, item)
                if status == m.Presence.UNVERIFIED:
                    return None
                if status == m.Presence.PRESENT:
                    matches.append(item)
                    break
        return matches
