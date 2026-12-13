"""Runtime-data lagrad på ConfigEntry.runtime_data (inte hass.data)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TypeAlias

from homeassistant.config_entries import ConfigEntry

from .coordinator import IbisCoordinator
from .player_coordinator import PlayerCoordinator


@dataclass
class IbisRuntimeData:
    """Allt en config entry behöver under körning."""

    coordinator: IbisCoordinator | PlayerCoordinator


InnebandyConfigEntry: TypeAlias = ConfigEntry[IbisRuntimeData]
