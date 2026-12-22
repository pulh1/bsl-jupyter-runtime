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
    snapshot = WorkerCatalog(uuid4()).snapshot()
    return graph, build_artifacts(snapshot, graph, EpfPacker(), notebook_header())


class StagePeer:
    """Decode actual registrations from the instruction, reporting their observed hashes."""

    def __init__(self):
        self.session = "one"
        self.sent = []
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
