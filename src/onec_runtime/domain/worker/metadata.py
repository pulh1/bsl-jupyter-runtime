"""Positive configuration facts available to a session."""
from dataclasses import dataclass

from onec_runtime.bsl.compilation.module.compiled_module import ModuleInfo


@dataclass(frozen=True, slots=True, repr=False)
class MetadataSnapshot:
    profile: str
    revision: int
    modules: tuple[ModuleInfo, ...]

    def extends(self, prior: "MetadataSnapshot") -> bool:
        if self.profile != prior.profile or self.revision < prior.revision:
            return False
        if self.revision == prior.revision:
            return self.modules == prior.modules
        return set(prior.modules).issubset(self.modules)
