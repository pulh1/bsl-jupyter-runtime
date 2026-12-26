"""A controlled wire peer and monotonic clock for the new debugger path."""
from collections import deque
from uuid import uuid4
from xml.etree import ElementTree as XML

import pytest


class Peer:
    def __init__(self):
        from onec_runtime.application.debugger.models import FrameAddress, ModuleAddress, SourcePoint
        from onec_runtime.infrastructure.rdbg.session import RdbgSession
        from onec_runtime.infrastructure.rdbg.client import RdbgClient
        from onec_runtime.rdbg.models import DebugTarget, TargetId

        self.now = 0.0
        self.signalled = False
        self.calls, self.budgets, self.payloads = [], [], []
        self.script = deque()
        self.session = RdbgSession(
            RdbgClient(self, "test", uuid4()), clock=lambda: self.now,
            stopped=lambda: self.signalled,
        )
        self.target, self.other = uuid4(), uuid4()
        self.location = SourcePoint(ModuleAddress("ExtensionModule", "", uuid4(), uuid4()), 2)

        def register(identity):
            return self.session._remember(DebugTarget(TargetId(identity, "test"), "Server", "Stopped"))

        self.frame = FrameAddress(register(self.target), 0)
        self.other_ref = register(self.other)
        self.key = None

    def respond(self, *responses):
        self.script.extend(responses)

    def exchange(self, command, payload, timeout_s):
        self.calls.append(command)
        self.budgets.append(timeout_s)
        self.payloads.append(payload)
        for node in XML.fromstring(payload or b"<empty/>").iter():
            if node.tag.endswith("expressionResultID"):
                self.key = node.text
        assert self.script, f"unexpected request: {command}"
        response = self.script.popleft()
        return response() if callable(response) else response

    def advance(self, seconds):
        self.now += seconds
        return b""

    def interrupt(self):
        self.signalled = True
        return b""

    def loss(self):
        raise TimeoutError

    def resume(self):
        from onec_runtime.application.debugger.models import Exact
        return self.session.continue_until_stop(self.frame.target, Exact(self.frame.target))

    def value(self, *, event=False, variables=False, error=False, key=None, text=None):
        import base64
        cmd = "<cmdID>exprEvaluated</cmdID>" if event else ""
        data = "<typeName>Number</typeName><valueDecimal>1</valueDecimal>"
        if text is not None:
            value = base64.b64encode(text.encode()).decode()
            data = f"<typeName>Строка</typeName><pres>{value}</pres>"
        info = "" if variables else f"<resultValueInfo>{data}</resultValueInfo>"
        return (
            f"<response><result>{cmd}<expressionResultID>{key or self.key}</expressionResultID>"
            f"{info}<errorOccurred>{str(error).lower()}</errorOccurred></result></response>"
        ).encode()

    def batch(self, *packets):
        return b"<response>" + b"".join(
            packet.removeprefix(b"<response>").removesuffix(b"</response>")
            for packet in packets
        ) + b"</response>"

    def ended(self, target=None):
        return (
            f"<response><result><cmdID>targetEnded</cmdID><targetID><id>{target or self.target}</id>"
            "<infoBaseAlias>test</infoBaseAlias></targetID></result></response>"
        ).encode()

    def stop(self, target=None):
        module = self.location.module
        frame = (
            f"<callStack><moduleID><type>ExtensionModule</type><extensionName>Runtime</extensionName>"
            f"<objectID>{module.object_id}</objectID><propertyID>{module.property_id}</propertyID>"
            "</moduleID><lineNo>2</lineNo></callStack>"
        )
        return (
            "<response><result><cmdID>callStackFormed</cmdID>"
            f"<targetID><id>{target or self.target}</id><infoBaseAlias>test</infoBaseAlias></targetID>"
            f"{frame}<callStack><moduleID/></callStack>{frame}</result></response>"
        ).encode()


@pytest.fixture
def rig():
    return Peer()
