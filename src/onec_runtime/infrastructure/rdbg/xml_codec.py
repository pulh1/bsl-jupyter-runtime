"""Validate wire envelopes before applying the shared RDBG data codecs."""

from collections.abc import Callable
from uuid import UUID
from xml.etree import ElementTree as ET

from onec_runtime.errors import ProtocolError
import onec_runtime.rdbg.xml_codec as native
from onec_runtime.rdbg.models import (
    DebugTarget,
    EvaluationResult,
    LocalVariablesResult,
    ModifyResult,
    TargetId,
)

from .messages import Event, Expression, Registry, TargetEnded, same_target


class RequestRejected(Exception):
    """The peer explicitly refused the request without applying it."""


def _name(node: ET.Element) -> str:
    return node.tag.rsplit("}", 1)[-1]


def _text(node: ET.Element) -> str:
    if len(node) or not (node.text or "").strip():
        raise ValueError("Expected scalar")
    return node.text.strip()


def _field(node: ET.Element, name: str) -> str:
    item, = node.findall(f"{{*}}{name}")
    return _text(item)


def _optional_field(node: ET.Element, name: str) -> str | None:
    if node.find(f"{{*}}{name}") is None:
        return None
    return _field(node, name)


def _response(payload: bytes) -> ET.Element:
    root = ET.fromstring(payload)
    if root.tag not in {"response", f"{{{native.RDBG_NS}}}response", f"{{{native.BASE_NS}}}response"}:
        raise ValueError("Invalid response root")
    if (root.text or "").strip() or any((item.tail or "").strip() for item in root):
        raise ValueError("Unexpected text in response")
    return root


def ui_absent(payload: bytes) -> bool:
    try:
        root = ET.fromstring(payload)
        description, = root.findall(".//{*}descr")
        message = _text(description).casefold()
        return (
            _name(root) == "exception"
            and "ui+ -" in message
            and "часть отладки не зарегистрирована" in message
        )
    except (ValueError, LookupError, ET.ParseError):
        return False


def _success(item: ET.Element) -> None:
    if _name(item) != "result":
        raise ValueError("Missing acknowledgement")
    result = _text(item).casefold()
    if result == "rejected":
        raise RequestRejected
    if result != "success":
        raise ValueError("Unrecognized acknowledgement")


def acknowledgement(payload: bytes) -> None:
    if payload:
        item, = _response(payload)
        _success(item)


def _identity(node: ET.Element) -> TargetId:
    seance = _optional_field(node, "seanceId")
    number = _optional_field(node, "seanceNo")
    instance = _optional_field(node, "infoBaseInstanceID")
    return TargetId(
        UUID(_field(node, "id")),
        _field(node, "infoBaseAlias"),
        UUID(seance) if seance else None,
        int(number) if number else None,
        UUID(instance) if instance else None,
        node.findtext("{*}configVersion", "").strip(),
    )


def registry(payload: bytes) -> Registry:
    root = _response(payload)
    items = list(root)
    if items and _name(items[0]) == "result":
        _success(items.pop(0))
    return Registry(_states(items), payload)


def _states(items: list[ET.Element]) -> tuple[DebugTarget, ...]:
    targets = []
    ids = set()
    for item in items:
        if _name(item) != "item":
            raise ValueError("Unexpected target registry entry")
        node, = item.findall("{*}targetID")
        identity = _identity(node)
        if identity.id in ids:
            raise ValueError("Ambiguous registry identity")
        ids.add(identity.id)
        targets.append(DebugTarget(
            identity, _field(node, "targetType"), _field(item, "state"),
            int(_field(item, "stateNum")),
        ))
    return tuple(targets)


def step(payload: bytes, *, target: TargetId) -> None:
    if not payload:
        return
    root = _response(payload)
    if root.find("{*}result") is not None:
        item, = root
        _success(item)
        return
    # A step state must identify the selected target, including all known
    # session coordinates. A state list is never evidence of a new stop.
    selected, = (t.target_id for t in _states(list(root)) if same_target(t.target_id, target))
    if (
        (target.seance_id is not None and selected.seance_id is None)
        or (target.seance_no is not None and selected.seance_no is None)
        or (target.infobase_instance_id is not None and selected.infobase_instance_id is None)
    ):
        raise ValueError("Incomplete step address")


def _expression(node: ET.Element) -> Expression:
    key, = node.findall(".//{*}expressionResultID")
    identities = node.findall(".//{*}targetID")
    identity = None
    if identities:
        address, = identities
        identity = _identity(address)
    return Expression(UUID(_text(key)), identity, ET.tostring(node, encoding="utf-8"))


def events(payload: bytes) -> tuple[Event, ...]:
    """Preserve all event kinds in arrival order, even around an expression."""
    if not payload:
        return ()
    root = _response(payload)
    batch: list[Event] = []
    for item in root:
        if _name(item) != "result":
            raise ValueError("Unexpected event envelope")
        command = _field(item, "cmdID")
        if command == "exprEvaluated":
            batch.append(_expression(item))
            continue
        address, = item.findall("{*}targetID")
        if command == "callStackFormed":
            packet = ET.Element("response")
            packet.append(item)
            stop, = native.parse_ping_events_from_document(packet)
            batch.append(stop)
        elif command == "targetStarted":
            batch.append(DebugTarget(_identity(address), _field(address, "targetType"), "Started"))
        elif command == "targetEnded":
            batch.append(TargetEnded(_identity(address)))
        else:
            raise ValueError("Unrecognized event")
    return tuple(batch)


def _result(event: Expression) -> ET.Element:
    item = ET.fromstring(event.payload)
    data = item.findall("{*}evalExprResBaseData")
    if data:
        item, = data
    _validate_error(item)
    return item


def _validate_error(item: ET.Element) -> None:
    fields = item.findall("{*}errorOccurred")
    if not fields:
        return
    field, = fields
    if len(field) or (field.text or "").casefold() not in {"true", "false"}:
        raise ValueError("Invalid calculation error flag")


def decode_evaluation(event: Expression) -> EvaluationResult:
    node = _result(event)
    if len(node.findall("{*}resultValueInfo")) != 1:
        raise ValueError("Expected a single value")
    if node.find("{*}localVariables") is not None:
        raise ValueError("Local variables in scalar result")
    try:
        return native.parse_eval_result(b"<response>" + event.payload + b"</response>")
    except ProtocolError:
        raise ValueError("Malformed evaluation") from None


def decode_locals(event: Expression) -> LocalVariablesResult:
    node = _result(event)
    if node.find("{*}resultValueInfo") is not None or node.find(".//{*}valueOfCollectionInfo") is not None:
        raise ValueError("Unexpected value in local variables")
    if all(node.find(f"{{*}}{name}") is None for name in (
        "localVariables", "calculationResult", "errorOccurred", "valueOfContextPropInfo",
    )):
        raise ValueError("Missing local variables result")
    try:
        result = native.parse_local_variables_result(b"<response>" + event.payload + b"</response>")
    except ProtocolError:
        raise ValueError("Malformed local variables") from None
    expected = len(node.findall(".//{*}localVariables")) + len(node.findall(".//{*}valueOfContextPropInfo"))
    if len(result.variables) != expected:
        raise ValueError("Incomplete local variables")
    return result


def direct[T](
    payload: bytes,
    *,
    target: TargetId,
    result_id: UUID,
    decode: Callable[[Expression], T],
) -> T | None:
    root = _response(payload)
    if not len(root):
        return None
    item, = root
    if _name(item) != "result":
        raise ValueError("Missing result")
    if not len(item):
        _success(item)
        raise ValueError("Missing calculation result")
    return decode(_correlated(item, target, result_id))


def _correlated(node: ET.Element, target: TargetId, result_id: UUID) -> Expression:
    event = _expression(node)
    if event.result_id != result_id or (
        event.target_id is not None and not same_target(event.target_id, target)
    ):
        raise ValueError("Unexpected result identity")
    return event


def modify(payload: bytes, *, target: TargetId, result_id: UUID) -> ModifyResult:
    state, = _response(payload)
    if _name(state) == "result":
        _success(state)
    if _name(state) != "newValueState":
        raise ValueError("Missing new value state")
    if _field(state, "evalResultState").casefold() not in {"correctly", "witherrors"}:
        raise ValueError("Invalid modification state")
    _validate_error(state)
    _correlated(state, target, result_id)
    return native.parse_modify_result(payload)
