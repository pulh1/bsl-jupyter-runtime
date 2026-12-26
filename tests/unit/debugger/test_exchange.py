"""One real serialization, one HTTP request, one command-specific decision."""

from uuid import UUID
from xml.etree import ElementTree as ET

import httpx
import pytest

from onec_runtime.infrastructure.rdbg.client import RdbgClient
from onec_runtime.infrastructure.rdbg.messages import (
    NoUsableReply,
    NotSent,
    Registry,
    Rejected,
    Reply,
)
from onec_runtime.infrastructure.rdbg.transport import RdbgTransport
from onec_runtime.infrastructure.rdbg.xml_codec import decode_evaluation, decode_locals
from onec_runtime.rdbg.models import DebugTarget, ModuleLocation, TargetId

UI = UUID(int=1)
TARGET = TargetId(UUID(int=2), "test", UUID(int=3))
POINT = ModuleLocation("ConfigModule", "", UUID(int=4), UUID(int=5), 7)
ID = UUID(int=6)
SERVER = DebugTarget(TARGET, "Server", "Working", 1)
STATES = f"""<response><item><targetID>
    <id>{TARGET.id}</id><infoBaseAlias>test</infoBaseAlias>
    <seanceId>{TARGET.seance_id}</seanceId><targetType>Server</targetType>
    </targetID><state>Working</state><stateNum>1</stateNum></item></response>""".encode()
SUCCESS = b"<response><result>success</result></response>"
RESULT = f"<expressionResultID>{ID}</expressionResultID><errorOccurred>false</errorOccurred>"
NUMBER = "<resultValueInfo><typeName>Number</typeName><valueDecimal>1</valueDecimal></resultValueInfo>"
VALUE = f"<response><result>{RESULT}{NUMBER}</result></response>".encode()
EMPTY = f"<response><result>{RESULT}</result></response>".encode()
WRITE = f"""<response><newValueState><evalResultState>correctly</evalResultState>
    {RESULT}{NUMBER}</newValueState></response>""".encode()


def exchange(call, body=b"", *, status=200, admit=None):
    requests = []

    def respond(request):
        requests.append(request)
        if isinstance(body, Exception):
            raise body
        return httpx.Response(status, content=body, headers={"Location": "/repeat"})

    transport = RdbgTransport("localhost", 1000, UI, http_transport=httpx.MockTransport(respond))
    try:
        client = RdbgClient(transport, "test", UI, admit=admit, timeout_s=5)
        return call(client), requests
    finally:
        transport.close()


@pytest.mark.parametrize(
    ("command", "call", "body"),
    [
        ("attachDebugUI", lambda c: c.attach_ui(), SUCCESS),
        ("initSettings", lambda c: c.init(), b""),
        ("setAutoAttachSettings", lambda c: c.auto_attach(("Server",)), b""),
        ("clearBreakOnNextStatement", lambda c: c.clear_first_break(), b""),
        ("attachDetachDbgTargets", lambda c: c.attach_target(TARGET), SUCCESS),
        ("getDbgAllTargetStates", lambda c: c.targets(), STATES),
        ("setBreakpoints", lambda c: c.points((POINT,)), b""),
        ("step", lambda c: c.step(TARGET), STATES),
        ("pingDebugUIParams", lambda c: c.poll(), b""),
        ("evalExpr", lambda c: c.evaluate(TARGET, "1", ID, stack_level=2), VALUE),
        ("evalLocalVariables", lambda c: c.locals(TARGET, 2, ID), EMPTY),
        ("modifyValue", lambda c: c.modify(TARGET, "x", "1", ID), WRITE),
        ("terminateDbgTarget", lambda c: c.terminate(SERVER, Registry((SERVER,), STATES)), b""),
        ("detachDebugUI", lambda c: c.detach_ui(), b""),
    ],
)
def test_command_uses_one_exchange(command, call, body):
    result, (request,) = exchange(call, body)
    assert isinstance(result, Reply)
    assert request.url.params["cmd"] == command
    if command == "pingDebugUIParams":
        assert request.url.params["dbgui"] == str(UI)
        assert result.value == ()
    elif command in {"evalExpr", "evalLocalVariables", "modifyValue"}:
        xml = ET.fromstring(request.content)
        assert xml.findtext(".//{*}expressionResultID") == str(ID)
        assert xml.findtext(".//{*}stackLevel") == ("0" if command == "modifyValue" else "2")
        assert result.value.result_id == ID
    elif command == "getDbgAllTargetStates":
        assert result.value.targets == (SERVER,)
    elif command == "terminateDbgTarget":
        assert str(TARGET.seance_id).encode() in request.content
    elif command in {"step", "attachDetachDbgTargets"}:
        assert str(TARGET.id).encode() in request.content
        assert result.value is None

    invalid, (_,) = exchange(call, b"<response><foreign/></response>")
    assert isinstance(invalid, NoUsableReply)


@pytest.mark.parametrize("call", [
    lambda c: c.points(()),
    lambda c: c.evaluate(TARGET, "x", ID, max_text_size=0),
    lambda c: c.step(TARGET, timeout_s=0),
    lambda c: c.modify(TARGET, "x", "1", ID, stack_level=2),
])
def test_serialization_or_expired_budget_prevents_dispatch(call):
    result, requests = exchange(call)
    assert isinstance(result, NotSent)
    assert not requests


def test_denied_admission_prevents_http():
    result, requests = exchange(lambda c: c.step(TARGET), admit=lambda: False)
    assert isinstance(result, NotSent)
    assert not requests


@pytest.mark.parametrize("body,status", [
    (httpx.ReadTimeout("private"), 200),
    (b"<response>", 200),
    (b"", 307),
    (b"private", 400),
])
def test_lost_poll_is_never_empty_or_retried(body, status):
    result, (request,) = exchange(lambda c: c.poll(timeout_s=0.25), body, status=status)
    assert isinstance(result, NoUsableReply)
    assert "private" not in result.reason
    assert request.extensions["timeout"]["read"] == 0.25


@pytest.mark.parametrize("body", [
    b"", b"<response>error</response>", b"<response><item/></response>",
    b"<response><result>failure</result></response>", b"<other/>",
    STATES.replace(b"<item>", b"<item><state>Bad</state>"),
])
def test_malformed_registry_cannot_prove_absence(body):
    result, _ = exchange(lambda c: c.targets(), body)
    assert isinstance(result, NoUsableReply)


def test_empty_registry_and_empty_poll_are_verified():
    result, _ = exchange(lambda c: c.targets(), b"<response/>")
    assert result.value.targets == ()
    assert exchange(lambda c: c.poll(), status=204)[0] == Reply(())


def test_timeout_budget_never_extends_the_http_limit():
    result, (request,) = exchange(lambda c: c.poll(timeout_s=30))
    assert result == Reply(())
    assert request.extensions["timeout"]["read"] == 5


def test_foreign_state_is_not_a_step_acknowledgement():
    foreign = STATES.replace(str(TARGET.seance_id).encode(), str(UUID(int=20)).encode())
    result, _ = exchange(lambda c: c.step(TARGET), foreign)
    assert isinstance(result, NoUsableReply)


def test_step_state_must_also_match_session_number():
    target = TargetId(TARGET.id, TARGET.infobase_alias, TARGET.seance_id, 1)
    foreign = STATES.replace(b"<targetType>", b"<seanceNo>2</seanceNo><targetType>")
    result, _ = exchange(lambda c: c.step(target), foreign)
    assert isinstance(result, NoUsableReply)


def test_explicit_rejection_differs_from_unknown_failure():
    result, _ = exchange(lambda c: c.step(TARGET), SUCCESS.replace(b"success", b"rejected"))
    assert isinstance(result, Rejected)
    result, _ = exchange(lambda c: c.step(TARGET), SUCCESS.replace(b"success", b"failure"))
    assert isinstance(result, NoUsableReply)


@pytest.mark.parametrize("call,body", [
    (lambda c: c.evaluate(TARGET, "1", ID), EMPTY),
    (lambda c: c.locals(TARGET, 0, ID), VALUE),
    (lambda c: c.modify(TARGET, "x", "1", ID), WRITE.replace(str(ID).encode(), str(UI).encode())),
    (lambda c: c.modify(TARGET, "x", "1", ID), WRITE.replace(b"correctly", b"unrecognized")),
    (lambda c: c.modify(TARGET, "x", "1", ID), WRITE.replace(b"false", b"invalid")),
    (lambda c: c.modify(TARGET, "x", "1", ID), WRITE.replace(
        b"<evalResultState>", b"<evalResultState>withErrors</evalResultState><evalResultState>",
    )),
    (lambda c: c.evaluate(TARGET, "1", ID), VALUE.replace(b"<result>", f"<result><targetID><id>{UI}</id></targetID>".encode())),
])
def test_mismatched_result_is_not_accepted(call, body):
    result, _ = exchange(call, body)
    assert isinstance(result, NoUsableReply)


def test_explicit_target_coordinates_must_agree_with_the_bound_session():
    def read(identity):
        return exchange(
            lambda c: c.evaluate(TARGET, "1", ID),
            VALUE.replace(b"<result>", b"<result>" + identity),
        )[0]

    light = f"<targetID><id>{TARGET.id}</id><infoBaseAlias>TEST</infoBaseAlias></targetID>".encode()
    foreign = light.replace(b"</targetID>", f"<seanceId>{UI}</seanceId></targetID>".encode())
    assert isinstance(read(light), Reply)
    assert isinstance(read(foreign), NoUsableReply)
    assert isinstance(read(light.replace(str(TARGET.id).encode(), str(UI).encode())), NoUsableReply)


@pytest.mark.parametrize(("decode", "data"), [
    (decode_evaluation, "<resultValueInfo/>"),
    (decode_locals, "<localVariables><localVariableName>x</localVariableName>"
                    "<resultValueInfo/></localVariables>"),
])
def test_invalid_deferred_data_fails_at_the_selected_decoder(decode, data):
    packet = f"<response><result><cmdID>exprEvaluated</cmdID>{RESULT}{data}</result></response>"
    response, _ = exchange(lambda c: c.poll(), packet.encode())
    event, = response.value
    assert event.result_id == ID
    with pytest.raises(ValueError):
        decode(event)


def test_foreign_result_id_cannot_complete_immediate_evaluation():
    response, _ = exchange(lambda c: c.evaluate(TARGET, "1", UI), VALUE)
    assert isinstance(response, NoUsableReply)


def test_malformed_boolean_cannot_hide_a_calculation_error():
    body = VALUE.replace(b"false", b" true ")
    result, _ = exchange(lambda c: c.evaluate(TARGET, "1", ID), body)
    assert isinstance(result, NoUsableReply)


def test_known_absent_ui_completes_detach_only():
    body = "<exception><descr>UI+ - часть отладки не зарегистрирована</descr></exception>".encode()
    assert exchange(lambda c: c.detach_ui(), body, status=400)[0] == Reply(None)
    assert not isinstance(exchange(lambda c: c.poll(), body, status=400)[0], Reply)
