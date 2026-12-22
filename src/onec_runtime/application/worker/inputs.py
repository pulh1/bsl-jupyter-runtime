"""Source requests at the Worker use-case boundary."""
from dataclasses import dataclass, field

from onec_runtime.bsl.source.artifacts import OriginalSource


@dataclass(frozen=True, slots=True)
class TemporaryModule:
    """Session-local common module supplied as BSL text without project files.

    The name must be free in the configured project and on the target.
    Loading it again updates the selected temporary module.
    """

    name: str
    text: str = field(repr=False)


ModuleInput = OriginalSource | TemporaryModule


class RevisionSource:
    """Allocate session-local source revisions for file and in-memory inputs."""

    def __init__(self):
        """Start with no revisions assigned to any module name."""
        self._revisions: dict[str, int] = {}

    def next(self, name: str) -> int:
        """Consume the next revision for this case-insensitive name, starting at one."""
        key = name.casefold()
        number = self._revisions.get(key, 0) + 1
        self._revisions[key] = number
        return number


class PreparationError(ValueError):
    """Local rejection of a module input before a publication attempt begins."""

    def __init__(self, code: str, diagnostic: object = None):
        """Associate a stable failure code with optional source-specific details."""
        super().__init__(code)
        self.code = code
        self.diagnostic = diagnostic
