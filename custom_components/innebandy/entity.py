"""Gemensamma basklasser för Innebandy-entiteter."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import IbisCoordinator
from .player_coordinator import PlayerCoordinator
from .summaries import stats_url


def _device_info(coordinator: IbisCoordinator | PlayerCoordinator) -> DeviceInfo:
    """En enhet per config entry, med länk till sidan på stats.innebandy.se."""
    return DeviceInfo(
        identifiers={(DOMAIN, coordinator.config_entry.entry_id)},
        name=coordinator.object_name,
        manufacturer="Innebandy",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url=stats_url(
            coordinator.object_type, coordinator.season_id, coordinator.object_id
        ),
    )


class IbisEntity(CoordinatorEntity[IbisCoordinator]):
    """Entitet för en hall eller ett lag. Ingen logik."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: IbisCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{key}"
        self._attr_device_info = _device_info(coordinator)


class PlayerEntity(CoordinatorEntity[PlayerCoordinator]):
    """Entitet för en spelare. Ingen logik."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: PlayerCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{key}"
        self._attr_device_info = _device_info(coordinator)
