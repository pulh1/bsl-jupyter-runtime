"""Stateful publication port for generation tests, independent of transport."""
from dataclasses import dataclass, field, replace
from hashlib import sha256
from uuid import uuid4

from onec_runtime.application.worker.ports import Evidence, PreparedRoot, TargetPlan, PointsRejected
from onec_runtime.domain.worker.generation import Registration


@dataclass
class Root:
    key: str
    modules: dict
    links: dict = field(default_factory=dict)
    state: dict = field(default_factory=dict)


class Target:
    def __init__(self):
        self.target_id = uuid4()
        self.active = None
        self.retained = {}
        self.prepared = {}
        self.records = {}
        self.events = []
        self.sent = []
        self.initializations = 0
        self.lost = set()
        self.reject = set()
        self.late = None
        self.plan_count = 0
        self.ended = False

    def plan(self, attempt_id, generation, previous_root, composition, artifacts):
        if self.ended:
            raise ValueError("target ended")
        self.plan_count += 1
        self.composition = composition
        self.keys = [(m.name, m.packed.sha256) for m in artifacts.modules]
        self.missing = [k for k in self.keys if k not in self.records]
        self.current = TargetPlan(
            attempt_id, self.target_id, generation, previous_root,
            "root_" + attempt_id.hex, sha256(str(self.keys).encode()).hexdigest(),
            (len(self.missing) + 9) // 10,
        )
        return self.current

    def _send(self, action, effect, *, index=None, operation=None):
        self.events.append(action)
        failed = action in self.reject
        result = Evidence(
            action, operation or self.current.attempt_id, self.target_id,
            "rejected" if failed else "confirmed", None if failed else effect(), index,
        )
        if action in self.lost:
            self.late = result
            return replace(result, outcome="unknown", facts=None)
        return result

    def stage_batch(self, plan, index):
        def register():
            for name, digest in self.missing[index * 10:index * 10 + 10]:
                self.sent.append((name, digest))
                self.records[name, digest] = Registration(
                    name, "registered_" + digest, digest, "private/" + digest,
                )
        return self._send("stage_batch", register, index=index)

    def prepare_root(self, plan):
        def create():
            self.initializations += 1
            modules = {name: object() for name, _ in self.keys}
            root = Root(plan.root_key, modules)
            for edge in self.composition.wiring:
                root.links[edge.source, edge.field] = (
                    modules[edge.name] if edge.kind == "overloaded" else "original:" + edge.name
                )
            self.prepared[plan.root_key] = root
            return PreparedRoot(plan, tuple(self.records[k] for k in self.keys))
        return self._send("prepare_root", create)

    def swap_root(self, prepared, retain_previous):
        def switch():
            assert (self.active.key if self.active else "") == prepared.plan.previous_root
            if retain_previous:
                self.retained[self.active.key] = self.active
            self.active = self.prepared.pop(prepared.plan.root_key)
            return prepared
        return self._send("swap_root", switch)

    def discard_root(self, prepared):
        def discard():
            del self.prepared[prepared.plan.root_key]
            return prepared
        return self._send("discard_root", discard)

    def release_root(self, root, operation_id):
        def release():
            del self.retained[root.root_key]
            return root.root_key
        return self._send("release_root", release, operation=operation_id)


class Points:
    def require_available(self):
        pass

    def __init__(self, target):
        self.target = target
        self.active = ()
        self.installed = ()
        self.policy = None
        self.observed = []

    def observe(self, plan, action, outcome):
        self.observed.append((action, outcome))

    def prepare(self, views, policy):
        self.policy = policy
        return views, self.active

    def _apply(self, action, views):
        self.target.events.append(action)
        if action in self.target.reject:
            raise PointsRejected()
        self.installed = views
        if action in self.target.lost:
            raise TimeoutError()

    def install(self, plan):
        self._apply("points", plan[0])

    def restore(self, plan):
        self._apply("restore", plan[1])

    def commit(self, plan):
        self.target.events.append("commit_points")
        if "commit_points" in self.target.reject:
            raise RuntimeError("local conflict")
        self.active = plan[0]
