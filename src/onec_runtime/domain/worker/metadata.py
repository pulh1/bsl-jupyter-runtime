"""Positive configuration facts available to a session."""
from dataclasses import dataclass

from onec_runtime.bsl.compilation.module.compiled_module import ModuleInfo


@dataclass(frozen=True, slots=True, repr=False)
class MetadataSnapshot:
    """Project modules discovered so far under one compilation profile.

    A missing name may still be undiscovered. Temporary modules belong
    to the Worker composition and never enter this snapshot.
    """

    profile: str
    revision: int
    modules: tuple[ModuleInfo, ...]

    def extends(self, prior: "MetadataSnapshot") -> bool:
        """Return whether existing resolutions remain valid under this snapshot.

        The profile must match. An equal revision requires identical facts.
        A newer revision may add modules while preserving every prior descriptor.
        """
        if self.profile != prior.profile or self.revision < prior.revision:
            return False
        if self.revision == prior.revision:
            return self.modules == prior.modules
        return set(prior.modules).issubset(self.modules)
