from uuid import uuid4

import pytest

from onec_runtime.application.debugger.models import Completed, Diagnostic, EvaluationError
from onec_runtime.infrastructure.worker.registrations import RegistrationStore
from onec_runtime.infrastructure.worker.target import TargetAdapter
from worker_target_cases import Debugger, RootPeer, candidate, prepare, selected


@pytest.mark.parametrize("outcome", ["stopped", "error", "lost"])
def test_distinguish_unsent_and_possible_swap(outcome):
    peer = RootPeer()
    debugger = Debugger(peer)
    target = TargetAdapter(RegistrationStore(uuid4()), lambda *args: debugger.evaluate(*args))
    prepared = prepare(target, candidate(selected("М")))
    if outcome == "stopped":
        debugger.denied = True
    elif outcome == "lost":
        peer.lose = True
    else:
        evaluate = debugger.evaluate

        def error_after_write(*args):
            evaluate(*args)
            return Completed(EvaluationError(Diagnostic("error")))

        debugger.evaluate = error_after_write
    result = target.swap_root(prepared, False)
    assert result.outcome == ("not_sent" if outcome == "stopped" else "unknown")
    assert bool(peer.active) == (outcome != "stopped")
    assert len(debugger.calls) == (2 if outcome == "stopped" else 3)


@pytest.mark.parametrize("corrupt_field", [None, 2, 3])
def test_receipts_across_real_debugger_codec(rig, corrupt_field):
    from xml.etree.ElementTree import fromstring

    from onec_runtime.application.worker.publication import Publisher
    from onec_runtime.application.worker.release import Releaser
    from onec_runtime.domain.worker.catalog import WorkerCatalog
    from worker_target import Points, Target
    from worker_target_cases import instruction

    peer = RootPeer()
    store = RegistrationStore(uuid4())
    catalog = WorkerCatalog()
    publisher = Publisher(catalog)
    points = Points(Target())

    def respond():
        packet = fromstring(rig.payloads[-1])
        expression = packet.findtext(".//{*}expression")
        raw = peer(instruction(expression))
        if corrupt_field and "|swap_root|" in raw:
            fields = raw.split("|")
            fields[corrupt_field] = str(uuid4())
            raw = "|".join(fields)
        return rig.value(text=raw)

    def evaluate_service(expression, options):
        return rig.session.evaluate(rig.frame, expression, options).result

    def publish(n):
        rig.respond(respond, respond, respond)
        return publisher.publish(
            catalog.snapshot(), *candidate(selected("М", str(n))),
            target=TargetAdapter(store, evaluate_service), points=points, policy="strict",
        )

    result = publish(1)
    assert rig.calls == ["evalExpr"] * 3
    assert peer.active["TargetId"] == str(store.placement_id)
    if corrupt_field:
        assert result.status == "unknown" and catalog.status().confirmed_root is None
        return
    assert result.status == "confirmed"
    pin = catalog.retain()
    assert publish(2).status == "confirmed"
    assert result.snapshot.generation.root_key in peer.retained
    rig.respond(respond)
    release = Releaser(catalog).release(
        pin, target=TargetAdapter(store, evaluate_service), points=points,
    )
    assert release.status == "confirmed"
    assert not peer.retained and rig.calls == ["evalExpr"] * 7
