from uuid import uuid4

from worker_target_cases import RootPeer
from test_worker_service import worker, ports, METHOD
from onec_runtime.application.worker.inputs import TemporaryModule
from onec_runtime.infrastructure.worker.target import TargetAdapter


def test_session_temporary_without_project():
    first, second = worker(), worker()
    peer = RootPeer()
    p = ports(TargetAdapter(uuid4(), peer))
    result = first.load_modules((TemporaryModule("А", METHOD),), **p)
    assert result.status == "confirmed"
    assert first.snapshot().generation.number == 1
    assert second.snapshot().generation is None
    assert "А" in peer.active["Modules"]


def test_supplied_invoke_can_lose_swap_confirmation():
    peer = RootPeer()
    sent = []

    def invoke(instruction):
        if "onec-worker-root-v2|swap_root|" in instruction:
            peer.lose = True
        sent.append(instruction)
        return peer(instruction)

    target = TargetAdapter(uuid4(), invoke)
    service = worker()
    lost = service.load_modules((TemporaryModule("А", METHOD),), **ports(target))
    assert peer.active is not None and lost.status == "unknown"
    assert service.load_modules((TemporaryModule("А", METHOD),), **ports(target)).status == "rejected"
    result = service.reconcile(lost.attempt_id, target.receive(peer.response))
    assert result.status == "confirmed"
    assert result.handle.generation == 1
    assert len(sent) == 3
