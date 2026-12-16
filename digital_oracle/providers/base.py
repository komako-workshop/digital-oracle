from __future__ import annotations

from abc import ABC
from dataclasses import dataclass


class ProviderError(RuntimeError):
    pass


class ProviderParseError(ProviderError):
    pass


class MissingDependencyError(ProviderError, ImportError):
    """An optional third-party package is not installed.

    Both a :class:`ProviderError` (so ``except ProviderError`` degrades like
    any other unavailable source) and an :class:`ImportError` (what earlier
    releases raised, and what the live smoke reports as ``SKIPPED``).
    ``install_hint`` is the shortest command that fixes it.
    """

    def __init__(self, message: str, *, package: str = "", install_hint: str = "") -> None:
        super().__init__(message)
        self.package = package
        self.install_hint = install_hint


@dataclass(frozen=True)
class ProviderMetadata:
    provider_id: str
    display_name: str
    capabilities: tuple[str, ...]


class SignalProvider(ABC):
    provider_id: str
    display_name: str
    capabilities: tuple[str, ...] = ()

    def describe(self) -> ProviderMetadata:
        return ProviderMetadata(
            provider_id=self.provider_id,
            display_name=self.display_name,
            capabilities=self.capabilities,
        )
