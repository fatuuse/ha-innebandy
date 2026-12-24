"""Knappen Uppdatera: hämtar lagets, hallens eller spelarens data direkt."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import IbisCoordinator
from .entity import IbisEntity, PlayerEntity
from .player_coordinator import PlayerCoordinator
from .runtime import InnebandyConfigEntry

# Coordinatorn sköter alla anrop; knappen startar bara en uppdatering.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: InnebandyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    if isinstance(coordinator, PlayerCoordinator):
        async_add_entities([PlayerRefreshButton(coordinator)])
    else:
        async_add_entities([IbisRefreshButton(coordinator)])


class IbisRefreshButton(IbisEntity, ButtonEntity):
    """Uppdatera en hall eller ett lag, inklusive tabell och trupp."""

    _attr_translation_key = "refresh"

    def __init__(self, coordinator: IbisCoordinator) -> None:
        super().__init__(coordinator, "refresh")

    async def async_press(self) -> None:
        await self.coordinator.async_refresh_now(include_standings=True)


class PlayerRefreshButton(PlayerEntity, ButtonEntity):
    """Uppdatera en spelare."""

    _attr_translation_key = "refresh"

    def __init__(self, coordinator: PlayerCoordinator) -> None:
        super().__init__(coordinator, "refresh")

    async def async_press(self) -> None:
        await self.coordinator.async_refresh_now()
