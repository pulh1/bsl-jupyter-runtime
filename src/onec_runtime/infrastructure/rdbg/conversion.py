"""Translate protocol data into consumer-owned, immutable values."""
from onec_runtime.application.debugger import models as app
from onec_runtime.rdbg.models import (
    EvaluationResult, LocalVariablesResult, ModuleLocation, StopEvent,
)

from . import messages as wire


def result[T](exchange: wire.Exchange, value: T) -> app.Result[T]:
    """Preserve dispatch evidence without exposing transport diagnostics."""
    if isinstance(exchange, wire.Reply):
        return app.Completed(value)
    return failure(exchange)


def failure(exchange: wire.NotSent | wire.Rejected | wire.NoUsableReply
            ) -> app.NotSent | app.Rejected | app.Unknown:
    """Classify an unsuccessful exchange without inventing a completion value."""
    if isinstance(exchange, wire.NotSent):
        kind = "opening_timeout" if exchange.reason == "opening_timeout" else "not_sent"
        return app.NotSent(app.Diagnostic(kind))
    if isinstance(exchange, wire.Rejected):
        return app.Rejected(app.Diagnostic("rejected"))
    return app.Unknown(app.Diagnostic("unconfirmed"))


def point(source: ModuleLocation) -> app.SourcePoint:
    """Keep extension and URL coordinates of a physical position."""
    return app.SourcePoint(app.ModuleAddress(
        source.module_type, source.url, source.object_id, source.property_id,
        source.extension_name, source.ext_id,
    ), source.line)


def location(source: app.SourcePoint) -> ModuleLocation:
    """Encode the physical point in the client's protocol vocabulary."""
    mod = source.module
    return ModuleLocation(mod.module_type, mod.url, mod.object_id, mod.property_id,
                          source.line, mod.extension_name, mod.ext_id)


def stopped(event: StopEvent, target: app.TargetRef) -> app.Stopped:
    """Retain protocol stack indices when unaddressable entries were filtered."""
    frames = tuple(
        app.Frame(app.FrameAddress(target, frame.level), point(frame.location))
        for frame in event.stack_frames
    )
    return app.Stopped(app.Stop(
        target, event.reason, frames,
        app.Diagnostic("runtime_error") if event.runtime_error else None,
        event.stop_by_breakpoint, event.suspended_by_other,
    ))


def evaluation(data: EvaluationResult | LocalVariablesResult,
               page: bool) -> app.Evaluation | app.Locals:
    """Map a correlated result to precisely one logical operation."""
    if data.error_occurred:
        return app.EvaluationError(app.Diagnostic("evaluation_failed"))
    if isinstance(data, LocalVariablesResult):
        return app.Variables(tuple(
            app.Variable(v.name, v.type_name, v.presentation, v.collection_size)
            for v in data.variables
        ))
    if page:
        return app.Page(tuple(
            app.Row(row.index, tuple(
                (cell.name, app.Value(
                    cell.type_name, cell.presentation, cell.value_string, cell.value_decimal,
                    cell.value_date_time, cell.value_boolean,
                )) for cell in row.cells
            )) for row in data.collection_rows
        ), data.collection_size)
    return app.Scalar(app.Value(
        data.type_name, data.presentation, data.value_string, data.value_decimal,
        type_code=data.type_code, collection_size=data.collection_size,
    ))
