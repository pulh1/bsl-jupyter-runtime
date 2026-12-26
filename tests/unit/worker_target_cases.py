"""The external instruction boundary for the Worker infrastructure tests."""

import json
import re
from base64 import b64decode
from hashlib import sha256
from uuid import uuid4

from onec_runtime.bsl.language.parser_target import PythonParserTarget, parse_raw_module
from onec_runtime.domain.worker.composition import ModuleOrigin, SelectedModule, compose


def selected(name, expression="1", *available, revision=1, temporary=False):
    from worker_cases import compiled_module

    source = f"Функция F() Экспорт\nВозврат {expression};\nКонецФункции"
    module = compiled_module(name, source, revision, available=available)
    return SelectedModule(module, ModuleOrigin.TEMPORARY if temporary else ModuleOrigin.PROJECT)


def candidate(*modules, methods=()):
    from onec_runtime.application.worker.artifacts import build_artifacts
    from onec_runtime.domain.worker.catalog import WorkerCatalog
    from onec_runtime.infrastructure.worker.epf import EpfPacker
    from onec_runtime.infrastructure.worker.notebook import notebook_header

    graph = compose(methods, modules)
    snapshot = WorkerCatalog().snapshot()
    return graph, build_artifacts(snapshot, graph, EpfPacker(), notebook_header())


class StagePeer:
    """Decode actual registrations from the instruction, reporting their observed hashes."""

    def __init__(self):
        self.session = "one"
        self.sent = []
        self.transfers = []
        self.fail_at = None
        self.response = None

    def __call__(self, source):
        parse_raw_module(source, PythonParserTarget.from_generated())
        txn, index, count, digest = re.search(
            r'"onec-worker-stage-batch-receipt", 2, "([^"]+)", (\d+), (\d+), "([^"]+)"',
            source,
        ).groups()
        names = re.findall(r'ВнешниеОбработки\.Подключить\(\w+, "(\w+)", Ложь\)', source)
        data = re.findall(r'Base64Значение\("([^"]+)"\)', source)
        artifacts = [sha256(b64decode(item, validate=True)).hexdigest() for item in data]
        self.sent.append(artifacts)
        self.transfers.extend(zip(names, artifacts, strict=True))
        connected = []
        failure = False
        for i, (name, sha) in enumerate(zip(names, artifacts, strict=True)):
            url = f"e1cib/tempstorage/{name}?seanceId={self.session}"
            if self.fail_at and i == self.fail_at[0]:
                phase = self.fail_at[1]
                known = phase in {"decode", "upload"}
                failure = {
                    "item_index": i, "phase": phase,
                    "outcome": "known_pre_swap" if known else "registration_outcome_unknown",
                    "orphan_url": False if known else url,
                    "diagnostic": "private platform diagnostic",
                }
                break
            connected.append({
                "registration_name": name, "artifact_sha256": sha, "temp_storage_url": url,
            })
        self.response = json.dumps({
            "schema": "onec-worker-stage-batch-receipt", "schema_version": 2,
            "transaction_id": txn, "batch_index": int(index), "batch_count": int(count),
            "batch_digest": digest, "status": "failed" if failure else "succeeded",
            "connected": connected, "failure": failure,
        })
        return self.response


def stage(target, inputs, number=1, previous="", attempt=None):
    plan = target.plan(attempt or uuid4(), number, previous, *inputs)
    for index in range(plan.batch_count):
        assert target.stage_batch(plan, index).outcome == "confirmed"
    return plan


def prepare(target, inputs, number=1, previous="", attempt=None):
    result = target.prepare_root(stage(target, inputs, number, previous, attempt))
    assert result.outcome == "confirmed"
    return result.facts


class PlatformFailure(Exception):
    pass


class RootPeer(StagePeer):
    """Execute the subset of the generated AST used by root mutations on Python objects."""

    def __init__(self):
        super().__init__()
        self.context = {}
        self.configuration = {}
        self.lookups = []
        self.created = []
        self.roots = []
        self.registrations = set()
        self.lose = self.raise_after = False
        self.fail_creation = None
        self.failure_position = "1,1"

    @property
    def active(self):
        return self.context.get("RuntimeWorkerActiveGeneration")

    @property
    def retained(self):
        return self.context.get("__OnecWorkerRetainedRoots", {})

    def __call__(self, source):
        import pytest

        try:
            if "ВнешниеОбработки.Подключить(" in source:
                doc = json.loads(super().__call__(source))
                self.registrations.update(row["registration_name"] for row in doc["connected"])
            else:
                module, _ = parse_raw_module(source, PythonParserTarget.from_generated())
                self.values = {
                    "e1cRuntimeКонтекст": self.context,
                    "ВнешниеОбработки": self.registrations,
                    "Метаданные": {"ОбщиеМодули": self.configuration},
                }
                self._execute(module.Elements)
                self.response = self.values["Результат"]
        except Exception as exc:
            pytest.fail(f"Test interpreter failed on a Worker instruction ({type(exc).__name__})")
        if self.raise_after:
            raise TimeoutError
        if self.lose:
            self.lose = False
            return None
        return self.response

    def _execute(self, block):
        for node in block.Items:
            match type(node).__name__:
                case "TryStatement":
                    try:
                        self._execute(node.TryBody)
                    except PlatformFailure as err:
                        self.error = str(err)
                        self._execute(node.ExceptBody)
                case "RaiseStatement":
                    raise PlatformFailure
                case "IfStatement":
                    if self._value(node.Condition):
                        self._execute(node.Then)
                    elif node.Else:
                        self._execute(node.Else.Body)
                case "SimpleStatement":
                    step, receiver = node.Head, self.values
                    while step.Next:
                        receiver = receiver[step.Head.Name]
                        step = step.Next
                    if step.Value is None:
                        self._access(receiver, step.Head)
                    else:
                        receiver[step.Head.Name] = self._value(step.Value)
                case _:
                    raise AssertionError(type(node).__name__)

    def _value(self, node):
        match type(node).__name__:
            case "ConstantLiteral":
                v = node.Value
                if v.startswith('"'):
                    return v[1:-1].replace('""', '"')
                if v.isdecimal():
                    return int(v)
                return {"ИСТИНА": True, "ЛОЖЬ": False, "НЕОПРЕДЕЛЕНО": None}[v]
            case "NewExpression":
                args = [self._value(arg) for arg in node.Arguments.Items] if node.Arguments else []
                if node.Type.startswith("Фиксирован"):
                    return args[0].copy()
                if node.Type == "Структура" and args:
                    return dict(zip(args[0].split(","), args[1:], strict=True))
                return [] if node.Type == "Массив" else {}
            case "AccessChain":
                value = self._access(self.values, node.Root)
                for step in node.Postfix:
                    value = self._access(value, step.Member)
                return value
            case "UnaryExpression":
                assert node.Operators == ("НЕ",)
                return not self._value(node.Value)
            case "BinaryExpression":
                a = self._value(node.Left)
                if node.Operator == "И":
                    return a and self._value(node.Right)
                b = self._value(node.Right)
                match node.Operator:
                    case "<>": return a != b
                    case "=": return a == b
                    case ">": return a > b
                    case "+": return a + b
                    case "-": return a - b
        raise AssertionError(type(node).__name__)

    def _access(self, receiver, node):
        if type(node).__name__ == "NameRef":
            return receiver[node.Name]
        args = [self._value(arg) for arg in node.Arguments.Items]
        match node.Callee.Name:
            case "Свойство":
                self.values[node.Arguments.Items[1].Root.Name] = receiver.get(args[0])
                return args[0] in receiver
            case "Создать":
                assert args[0] in receiver
                if self.fail_creation == len(self.created):
                    raise PlatformFailure(
                        f"{{ВнешняяОбработка.{args[0]}.МодульОбъекта({self.failure_position})}}: "
                        "Ошибка\n[ОшибкаКомпиляцииВстроенногоЯзыка]"
                    )
                obj = {}
                self.created.append(obj)
                return obj
            case "Вычислить":
                self.lookups.append(args[0])
                if args[0] in self.values:
                    return self.values[args[0]]
                if args[0] not in self.configuration:
                    raise PlatformFailure
                return self.configuration[args[0]]
            case "Получить" | "Найти": return receiver.get(args[0])
            case "ТипЗнч": return type(args[0])
            case "Вставить":
                receiver[args[0]] = args[1]
                if receiver is self.context and args[0] == "RuntimeWorkerActiveGeneration":
                    self.roots.append(args[1])
            case "Удалить": receiver.pop(args[0], None)
            case "Добавить": receiver.append(args[0])
            case "ПодробноеПредставлениеОшибки": return args[0]
            case "ИнформацияОбОшибке": return self.error
            case "СокрЛП": return args[0].strip()
            case "СтрЗаканчиваетсяНа": return args[0].endswith(args[1])
            case "СтрНайти": return args[0].find(args[1]) + 1
            case "СтрДлина": return len(args[0])
            case "Сред": return args[0][args[1]-1:args[1]-1+args[2]]
            case "Лев": return args[0][:args[1]]
            case _: raise AssertionError(node.Callee.Name)


def instruction(expression):
    prefix = "RuntimeKernelServer.ВыполнитьКодВКонтекстеMain(e1cRuntimeКонтекст, "
    assert expression.startswith(prefix) and expression.endswith(")")
    source = "\n".join(
        part[1:-1].replace('""', '"')
        for part in expression[len(prefix):-1].split(" + Символы.ПС + ")
    )
    suffix = "\nРезультатИнструкции = Результат;"
    assert source.endswith(suffix)
    return source.removesuffix(suffix)


class Debugger:
    def __init__(self, peer):
        from onec_runtime.application.debugger.models import FrameAddress

        self.peer = peer
        self.frame = FrameAddress(uuid4(), 3)
        self.calls = []
        self.denied = False

    def evaluate(self, frame, expression, options):
        from onec_runtime.application.debugger.models import (
            Completed, Diagnostic, NotSent, Outcome, Scalar, Unknown, Value,
        )

        assert frame == self.frame
        if self.denied:
            return Outcome(NotSent(Diagnostic("stopped")))
        self.calls.append(frame)
        try:
            reply = self.peer(instruction(expression))
        except TimeoutError:
            reply = None
        if reply is None:
            return Outcome(Unknown(Diagnostic("missing")))
        return Outcome(Completed(Scalar(Value("Строка", value_string=reply))))


def adapter(peer, store=None):
    from onec_runtime.infrastructure.worker.registrations import RegistrationStore
    from onec_runtime.infrastructure.worker.target import TargetAdapter

    debugger = Debugger(peer)
    return TargetAdapter(store or RegistrationStore(uuid4()), debugger, debugger.frame)
