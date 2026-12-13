"""Gemensamma basklasser för Innebandy-entiteter."""

from __future__ import annotations

from typing import Generic, TypeVar

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import IbisCoordinator
from .player_coordinator import PlayerCoordinator
from .summaries import stats_url

_CoordinatorT = TypeVar("_CoordinatorT", IbisCoordinator, PlayerCoordinator)


class InnebandyEntity(CoordinatorEntity[_CoordinatorT], Generic[_CoordinatorT]):
    """Sätter namnmodell, unique_id och enhet. Ingen logik."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: _CoordinatorT, key: str) -> None:
        super().__init__(coordinator)
        entry_id = coordinator.config_entry.entry_id
        self._attr_unique_id = f"{entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name=coordinator.object_name,
            manufacturer="Innebandy",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=stats_url(
                coordinator.object_type, coordinator.season_id, coordinator.object_id
            ),
        )


class IbisEntity(InnebandyEntity[IbisCoordinator]):
    """Entitet för en hall eller ett lag."""


class PlayerEntity(InnebandyEntity[PlayerCoordinator]):
    """Entitet för en spelare."""
