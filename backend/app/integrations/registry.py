"""Platform connector registry.

No connector is registered in production yet. Real connectors are added per platform in the
phases defined in the requirements (Meta first in Stage 2). Until then, OAuth start and publishing
for every platform return an explicit PLATFORM_NOT_AVAILABLE error.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from app.integrations.base import Connector

_connectors: dict[str, Connector] = {}


def register_connector(connector: Connector) -> None:
    if not connector.platform:
        raise ValueError("Connector must declare its platform.")
    _connectors[connector.platform] = connector


def get_connector(platform: str) -> Connector | None:
    return _connectors.get(platform)


def registered_platforms() -> list[str]:
    return sorted(_connectors)


@contextmanager
def override_connectors(*connectors: Connector) -> Iterator[None]:
    """Temporarily replace registrations. Intended for automated tests only."""
    saved = dict(_connectors)
    _connectors.clear()
    for connector in connectors:
        register_connector(connector)
    try:
        yield
    finally:
        _connectors.clear()
        _connectors.update(saved)
