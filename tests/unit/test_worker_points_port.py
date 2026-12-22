from uuid import UUID, uuid4

import pytest
from worker_cell_cases import cell
from worker_target import Target
from worker_target_cases import RootPeer

from onec_runtime.application.worker.artifacts import build_artifacts
from onec_runtime.application.worker.inputs import RevisionSource, TemporaryModule
from onec_runtime.application.worker.ports import Evidence, PointsRejected
from onec_runtime.application.worker.publication import Publisher
from onec_runtime.application.worker.service import WorkerService
from onec_runtime.breakpoint_workspace import BreakpointWorkspaceController, WorkspaceSnapshot
from onec_runtime.domain.worker.catalog import WorkerCatalog
from onec_runtime.domain.worker.composition import compose
from onec_runtime.execution.worker_points import WorkerPoints
from onec_runtime.infrastructure.worker.epf import EpfPacker
from onec_runtime.infrastructure.worker.notebook import notebook_header
from onec_runtime.infrastructure.worker.target import TargetAdapter
from onec_runtime.rdbg.models import ModuleLocation
from onec_runtime.worker_breakpoints import WorkerBreakpointCoordinator


class Installation:
    def __init__(self):
        self.calls = []
        self.lose = False

    def set_breakpoints(self, locations):
        self.calls.append(locations)
        if self.lose:
            raise TimeoutError()


class Environment:
    def __init__(self, *, shielded=False):
        self.catalog = WorkerCatalog(uuid4())
        self.publisher = Publisher(self.catalog)
        self.target, self.packer = Target(), EpfPacker()
        self.definitions = WorkerBreakpointCoordinator(session_id=self.catalog.session_id)
        self.port = Installation()
        locations = tuple(
            ModuleLocation("ExtensionModule", "", UUID(int=1), UUID(int=2), n)
            for n in (1, 5, 7)
        )
        self.initial = WorkspaceSnapshot(0, locations[0], locations[1:2], locations[2:], (), shielded)
        self.default = Installation()
        self.workspace = BreakpointWorkspaceController(self.default, self.initial)
        self.points = WorkerPoints(self.definitions, self.workspace, port=self.port)

    def add(self, method, *, enabled=True):
        proposal = self.definitions.prepare_add(
            method.source.ref, "Worker", 2, enabled=enabled, column=None,
        )
        self.definitions.commit(proposal)
        return proposal.result_id

    def service(self):
        return WorkerService(
            self.catalog.session_id, None, RevisionSource(), self.packer, notebook_header()
        )

    def publish(self, methods, policy="strict"):
        before = self.catalog.snapshot()
        graph = compose(self.catalog.plan_methods(before, methods).bindings, ())
        packed = build_artifacts(before, graph, self.packer, "")
        return self.publisher.publish(
            before, graph, packed, target=self.target, points=self.points, policy=policy,
        )


def methods():
    return (
        cell("Процедура F()\nX=1;\nКонецПроцедуры", "A", 1)
        + cell("Процедура G()\nX=2;\nКонецПроцедуры", "B", 1)
    )


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("shielded", [True, False])
def test_reload_conflicts(enabled, shielded):
    env = Environment(shielded=shielded)
    first, second = methods()
    conflict = env.add(first, enabled=enabled)
    stable = env.add(second)
    original = env.publish((first, second)).snapshot
    pin = env.catalog.retain()
    replacement = cell("Процедура F()\nX=3;\nY=2;\nКонецПроцедуры", "A", 2)
    strict = env.publish(replacement)
    if enabled:
        assert strict.status == "rejected"
        assert env.catalog.snapshot() is original
        assert len(env.port.calls) == 1
    else:
        assert strict.status == "confirmed"
    assert env.definitions.status(conflict).enabled is enabled

    before = env.workspace.confirmed_snapshot
    previous_report = env.points.last_reload_report
    env.target.reject.add("swap_root")
    refusal = env.publish(replacement, "reset_incompatible")
    assert refusal.status == "rejected"
    assert env.workspace.confirmed_snapshot.effective_locations == before.effective_locations
    assert env.points.last_reload_report is previous_report
    assert env.definitions.status(conflict).enabled is enabled
    env.target.reject.clear()
    result = env.publish(replacement, "reset_incompatible")
    assert result.status == "confirmed"
    assert env.points.last_reload_report.committed_removals == (conflict,)
    assert [s.breakpoint.id for s in env.definitions.list_statuses()] == [stable]
    assert env.definitions.status(stable).installed_binding_count == 2
    assert pin.snapshot is original
    current = env.workspace.confirmed_snapshot
    assert current.shielded is shielded
    assert current.captures == env.initial.captures
    assert current.ordinary_users == env.initial.ordinary_users
    assert sorted(slot.line for slot in current.worker_slots) == [5, 6]
    assert env.port.calls[-1] == env.initial.effective_locations + current.worker_slots
    assert not env.default.calls

    release = env.points.prepare((result.snapshot,), "release")
    env.points.install(release)
    env.points.commit(release)
    assert [s.line for s in env.workspace.confirmed_snapshot.worker_slots] == [6]
    assert env.points.last_reload_report.committed_removals == (conflict,)


def test_shared_slot():
    env = Environment()
    first, _ = methods()
    original = env.publish((first,)).snapshot
    shifted, = cell("// extra\n" + first.source.text, "A", 2)
    shifted_view = env.catalog.rebind(
        original.version, env.catalog.plan_methods(original, (shifted,))
    )
    before = env.add(first)
    proposal = env.definitions.prepare_add(shifted.source.ref, "Worker", 3, enabled=True, column=None)
    env.definitions.commit(proposal)
    plan = env.points.prepare((shifted_view, original), "release")
    env.points.install(plan)
    env.points.commit(plan)
    assert len(env.port.calls) == 1
    slot, = env.workspace.confirmed_snapshot.worker_slots
    assert slot.line == 2
    assert slot.url == original.generation.registrations[0].temp_storage_url
    assert env.definitions.status(before).installed_binding_count == 1
    assert env.definitions.status(proposal.result_id).installed_binding_count == 1


@pytest.mark.parametrize("owner", ["definitions", "workspace"])
def test_stale_points_rejected_before_effect(owner):
    env = Environment()
    snapshot = env.publish(methods()).snapshot
    env.add(snapshot.bindings[0])
    plan = env.points.prepare((snapshot,), "strict")
    if owner == "definitions":
        env.add(snapshot.bindings[1])
    else:
        env.workspace.install(env.workspace.prepare(
            captures=env.initial.captures, ordinary_users=env.initial.ordinary_users,
            worker_slots=(), shielded=False,
        ))
    with pytest.raises(PointsRejected):
        env.points.install(plan)
    assert not env.port.calls


@pytest.mark.parametrize("outcome", ["confirmed", "rejected"])
def test_late_install_receipt_never_replays(outcome):
    env = Environment()
    service = env.service()
    first, _ = methods()
    point = env.add(first)
    env.port.lose = True
    result = service.publish_methods((first,), target=env.target, points=env.points)
    assert result.status == "unknown"
    assert env.definitions.status(point).installed_binding_count == 0
    assert env.points.last_reload_report is None
    foreign = Evidence("points", uuid4(), env.target.target_id, outcome)
    assert service.reconcile(result.attempt_id, foreign).status == "unknown"
    late = Evidence("points", result.attempt_id, env.target.target_id, outcome)
    assert service.reconcile(result.attempt_id, late).status == outcome
    assert len(env.port.calls) == 1
    assert env.definitions.status(point).installed_binding_count == int(outcome == "confirmed")


def test_late_release_keeps_active_and_forgets_only_discarded_slots():
    env = Environment()
    service = env.service()
    ports = dict(target=env.target, points=env.points)
    first, second = methods()
    stable = env.add(second)
    old = service.publish_methods((first, second), **ports).snapshot
    pin = service.retain()
    changed = cell("Процедура F()\nX=2;\nX=3;\nКонецПроцедуры", "A", 2)
    current = service.publish_methods(changed, **ports).snapshot
    assert env.definitions.status(stable).installed_binding_count == 2
    env.port.lose = True
    result = service.release(pin, **ports)
    assert result.status == "unknown"
    assert old.generation.root_key in env.target.retained
    reply = Evidence("points", result.operation_id, env.target.target_id, "confirmed")
    assert service.reconcile(result.operation_id, reply).status == "confirmed"
    assert len(env.port.calls) == 3
    slot, = env.workspace.confirmed_snapshot.worker_slots
    assert slot.url == current.generation.registrations[0].temp_storage_url
    assert env.definitions.status(stable).installed_binding_count == 1
    assert not env.target.retained


def test_service_reset_drops_incompatible_module_point_only_on_confirmation():
    env = Environment()
    service = env.service()
    peer = RootPeer()
    ports = dict(target=TargetAdapter(uuid4(), peer), points=env.points)
    unit = TemporaryModule("М", "Функция F() Экспорт\nВозврат 7;\nКонецФункции")
    original = service.load_modules((unit,), **ports).snapshot
    ref = original.modules[0].compiled.source.ref
    definition = env.definitions.prepare_add(ref, "М", 2, enabled=True, column=None)
    env.definitions.commit(definition)
    service.publish_methods(methods(), **ports)
    pin = service.retain()
    assert env.definitions.status(definition.result_id).installed_binding_count == 1
    old_slot, = env.workspace.confirmed_snapshot.worker_slots
    assert old_slot.url == original.generation.registrations[0].temp_storage_url
    assert old_slot.line == 2
    assert service.load_modules((unit,), **ports).status == "rejected"
    assert service.snapshot() is pin.snapshot
    updated = service.load_modules((unit,), **ports, policy="reset_incompatible")
    assert updated.status == "confirmed"
    assert env.points.last_reload_report.committed_removals == (definition.result_id,)
    assert not env.workspace.confirmed_snapshot.worker_slots
    assert pin.snapshot.generation.root_key in peer.retained
    assert service.release(pin, **ports).status == "confirmed"
    assert not peer.retained


def test_observed_restore_does_not_send_a_second_restore():
    env = Environment()
    service = env.service()
    ports = dict(target=env.target, points=env.points)
    first, _ = methods()
    point = env.add(first)
    env.target.reject.add("swap_root")
    env.port.lose = True
    pending = service.publish_methods((first,), **ports)
    late = Evidence("points", pending.attempt_id, env.target.target_id, "confirmed")
    assert service.reconcile(pending.attempt_id, late).status == "unknown"
    assert service.reconcile(pending.attempt_id, late).status == "unknown"
    restored = Evidence("restore", pending.attempt_id, env.target.target_id, "confirmed")
    assert service.reconcile(pending.attempt_id, restored).status == "rejected"
    assert env.target.events.count("swap_root") == 1
    assert env.definitions.status(point).installed_binding_count == 0
    assert len(env.port.calls) == 2
    assert env.port.calls[-1] == env.initial.effective_locations
    assert env.workspace.confirmed_snapshot.effective_locations == env.initial.effective_locations
    env.workspace.require_confirmed()


def test_local_commit_ack_lost_does_not_repeat_remote_effects(monkeypatch):
    env = Environment()
    service = env.service()
    first, _ = methods()
    env.add(first)
    commit = WorkerBreakpointCoordinator.commit_points

    def commit_and_lose_ack(owner, plan):
        commit(owner, plan)
        raise TimeoutError()

    with monkeypatch.context() as patch:
        patch.setattr(WorkerBreakpointCoordinator, "commit_points", commit_and_lose_ack)
        result = service.publish_methods((first,), target=env.target, points=env.points)
    assert result.status == "points_pending"
    version = env.definitions.snapshot().catalog_version
    assert service.status().confirmed_root == env.target.active.key
    assert service.reconcile(result.attempt_id).status == "confirmed"
    assert env.definitions.snapshot().catalog_version == version
    assert env.target.events.count("swap_root") == 1
    assert len(env.port.calls) == 1


def test_unconfirmed_workspace_blocks_publication_before_initialization():
    env = Environment()
    env.workspace.quarantine()
    result = env.service().publish_methods(methods(), target=env.target, points=env.points)
    assert result.status == "rejected" and result.diagnostic == "points_unavailable"
    assert result.attempt_id is None
    assert env.target.events == [] and env.target.initializations == 0
