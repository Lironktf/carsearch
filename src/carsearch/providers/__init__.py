"""Provider registry. Providers are independently replaceable; nothing else imports marketplace internals."""
from __future__ import annotations

from typing import Callable

from carsearch.providers.base import BaseProvider, ProviderError, ProviderUnavailable, SearchPage  # noqa: F401

_REGISTRY: dict[str, Callable[[], BaseProvider]] = {}
_INSTANCES: dict[str, BaseProvider] = {}


def register(name: str, factory: Callable[[], BaseProvider]) -> None:
    _REGISTRY[name] = factory


def get_provider(name: str) -> BaseProvider:
    _ensure_builtin()
    if name not in _REGISTRY:
        raise KeyError(f"Unknown provider '{name}'. Known: {sorted(_REGISTRY)}")
    if name not in _INSTANCES:
        _INSTANCES[name] = _REGISTRY[name]()
    return _INSTANCES[name]


def list_providers() -> list[str]:
    _ensure_builtin()
    return sorted(_REGISTRY)


def _ensure_builtin() -> None:
    if _REGISTRY:
        return
    from carsearch.providers.autotrader.provider import AutoTraderProvider
    from carsearch.providers.cargurus.provider import CarGurusProvider
    from carsearch.providers.facebook.provider import FacebookProvider
    from carsearch.providers.kijiji.provider import KijijiProvider

    register("autotrader", AutoTraderProvider)
    register("cargurus", CarGurusProvider)
    register("kijiji", KijijiProvider)
    register("facebook", FacebookProvider)
