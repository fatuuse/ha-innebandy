"""Coordinator för en spelare: en hämtning per dygn."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import IbisApiClient
from .const import DOMAIN, PLAYER_REFRESH_INTERVAL, ObjectType
from .exceptions import IbisApiError, IbisAuthError, IbisConnectionError
from .models import PlayerData
from .shared import sync_handshake_issue
from .summaries import build_player_data

if TYPE_CHECKING:
    from .runtime import InnebandyConfigEntry

_LOGGER = logging.getLogger(__name__)


class PlayerCoordinator(DataUpdateCoordinator[PlayerData]):
    """Hämtar spelarens statistik, karriär och licenser. Två anrop per dygn."""

    config_entry: InnebandyConfigEntry
    object_type = ObjectType.PLAYER
    # Spelarsidan är inte knuten till en säsong.
    season_id = 0

    def __init__(
        self,
        hass: HomeAssistant,
        entry: InnebandyConfigEntry,
        client: IbisApiClient,
        player_id: int,
        name: str,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_player",
            update_interval=timedelta(seconds=PLAYER_REFRESH_INTERVAL),
        )
        self.client = client
        self.object_id = player_id
        self.object_name = name.strip()
        self._not_found_issue_id = f"object_not_found_{entry.entry_id}"

    async def _async_update_data(self) -> PlayerData:
        try:
            return await self._update()
        finally:
            sync_handshake_issue(self.hass, self.client.auth)

    async def _update(self) -> PlayerData:
        try:
            profile, career = await asyncio.gather(
                self.client.get_player(self.object_id),
                self.client.get_player_career(self.object_id),
            )
        except IbisApiError as err:
            if err.status == 404:
                self._create_not_found_issue()
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="api_error",
                translation_placeholders={"status": str(err.status)},
            ) from err
        except IbisConnectionError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="connection_error"
            ) from err
        except IbisAuthError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="auth_error"
            ) from err
        ir.async_delete_issue(self.hass, DOMAIN, self._not_found_issue_id)
        return build_player_data(profile, career)

    async def async_refresh_now(self, include_standings: bool = False) -> None:
        """Uppdatera direkt (tjänsten innebandy.refresh)."""
        await self.async_refresh()

    @callback
    def _create_not_found_issue(self) -> None:
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self._not_found_issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="object_not_found",
            translation_placeholders={"name": self.object_name},
        )
