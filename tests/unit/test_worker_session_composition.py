import pytest

from onec_runtime.application.worker.inputs import TemporaryModule
from onec_runtime.domain.worker.catalog import CatalogError
from test_worker_service import Command, METHOD, placement


def test_empty_and_expired_views_do_not_bypass_placement():
    first, second = Command(), Command()
    binding = placement(first)
    with pytest.raises(RuntimeError, match="foreign"):
        binding.for_command(second)
    view = binding.for_command(first)
    first.active = False
    for operation in (view.snapshot, view.status, lambda: view.publish_methods(()),
                      lambda: view.load_path("missing"), view.retain):
        with pytest.raises(RuntimeError, match="expired"):
            operation()


def test_identical_generations_cannot_exchange_pins_or_api_handles():
    first, second = Command(), Command()
    a = placement(first).for_command(first)
    b = placement(second).for_command(second)
    packet = (TemporaryModule("М", METHOD),)
    left, right = a.load_modules(packet), b.load_modules(packet)
    assert left.handle.generation == right.handle.generation == 1
    assert left.handle is not right.handle
    pin = a.retain()
    before = len(first.debugger.calls), len(second.debugger.calls)
    for operation in (lambda: b.release(pin), lambda: b.release_handle(left.handle),
                      lambda: b.retain(left.snapshot)):
        with pytest.raises(CatalogError):
            operation()
    assert before == (len(first.debugger.calls), len(second.debugger.calls))
    assert a.release(pin).status == b.release_handle(right.handle).status == "confirmed"
