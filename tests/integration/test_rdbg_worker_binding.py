"""Opt-in qualification of the new binding in a disposable live service loop.

The plugin's rdbg_worker_loop fixture owns opening and teardown. It exposes a
LiveBinding as binding, run_until_capture(pin) returning the verified StopRef,
and resume_to_service(stop, pin) returning the manifest observed by the
original MAIN. Both transitions must use the same binding and actual 1C.
The provider records raw traces outside this checkout.
"""
import os
from uuid import uuid4

import pytest

from onec_runtime.application.debugger.models import Completed, Scalar
from onec_runtime.application.worker.inputs import TemporaryModule
from onec_runtime.infrastructure.assembly import LiveBinding
from onec_runtime.infrastructure.worker.stage import service_expression


pytestmark = [pytest.mark.integration, pytest.mark.live_1c,
              pytest.mark.skipif(os.environ.get("ONEC_RUN_WORKER_UNIVERSE_INTEGRATION") != "1",
                                 reason="requires an explicitly authorized disposable 1C base")]


def _verify_active(access, expected):
    expression = service_expression(
        "Результат = e1cRuntimeКонтекст.RuntimeWorkerActiveGeneration.ManifestSha256;"
    )
    outcome = access.evaluate_service(expression)
    if not isinstance(outcome.result, Completed) or not isinstance(outcome.result.value, Scalar):
        pytest.fail("No active generation observation", pytrace=False)
    value = outcome.result.value.value
    if (value.value_string or value.presentation) != expected:
        pytest.fail("Unexpected active generation", pytrace=False)


@pytest.mark.parametrize("kind", ["File", "Server"])
def test_same_placement_across_service_and_capture(request, kind):
    try:
        loop = request.getfixturevalue("rdbg_worker_loop")
    except pytest.FixtureLookupError as exc:
        if exc.argname != "rdbg_worker_loop":
            raise
        pytest.skip("requires the live rdbg_worker_loop provider")
    if loop.kind != kind:
        pytest.skip("provider uses another deployment mode")
    binding = loop.binding
    assert isinstance(binding, LiveBinding)
    method = "Функция F() Экспорт\nВозврат 1;\nКонецФункции"
    with binding.command(uuid4()) as ctx:
        access, worker = ctx.access, ctx.worker
        first = worker.load_modules((TemporaryModule("ProbeModule", method),))
        assert first.status == "confirmed"
        pin = worker.retain(first.snapshot)
        _verify_active(access, pin.snapshot.generation.manifest_id)
    stop = loop.run_until_capture(pin)
    with binding.command(uuid4(), expected=stop) as ctx:
        access, worker = ctx.access, ctx.worker
        _verify_active(access, pin.snapshot.generation.manifest_id)
        second = worker.load_modules((TemporaryModule("ProbeModule", method.replace("1", "2")),))
        assert second.status == "confirmed"
        _verify_active(access, second.snapshot.generation.manifest_id)
    if loop.resume_to_service(stop, pin) != pin.snapshot.generation.manifest_id:
        pytest.fail("MAIN lost its retained generation", pytrace=False)
    with binding.command(uuid4()) as ctx:
        access, worker = ctx.access, ctx.worker
        assert worker.release(pin).status == "confirmed"
        _verify_active(access, second.snapshot.generation.manifest_id)
