"""Source requests at the Worker use-case boundary."""
from dataclasses import dataclass, field

from onec_runtime.bsl.source.artifacts import OriginalSource


@dataclass(frozen=True, slots=True)
class TemporaryModule:
    name: str
    text: str = field(repr=False)


ModuleInput = OriginalSource | TemporaryModule


class RevisionSource:
    """Session-local sequence shared by file and in-memory inputs."""

    def __init__(self):
        self._revisions: dict[str, int] = {}

    def next(self, name: str) -> int:
        key = name.casefold()
        number = self._revisions.get(key, 0) + 1
        self._revisions[key] = number
        return number


class PreparationError(ValueError):
    def __init__(self, code: str, diagnostic: object = None):
        super().__init__(code)
        self.code = code
        self.diagnostic = diagnostic
