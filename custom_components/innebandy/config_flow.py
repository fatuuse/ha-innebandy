"""Config flow: välj typ → sök på namn → välj bland träffar.

Spelare läggs till med ID eller länk till spelarsidan på stats.innebandy.se.

Flödet använder en egen aiohttp-session (egen cookiejar för handshake).
Den stängs när flödet är klart eller avbryts (async_remove), så att varje
sökning inte lämnar en öppen session kvar.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Final

import aiohttp
import voluptuous as vol
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .api import IbisApiClient
from .auth import IbisAuth
from .const import (
    CONF_EVENTS,
    CONF_LIVE_INTERVAL,
    CONF_OBJECT_ID,
    CONF_OBJECT_NAME,
    CONF_PLAY,
    CONF_PLAY_CHANNEL,
    CONF_PLAYERS,
    CONF_SEASON_ID,
    CONF_TYPE,
    CURRENT_SEASON_ID,
    DOMAIN,
    LIVE_INTERVAL_OPTIONS,
    POLL_PROFILES,
    SEASON_AUTO,
    STATS_BASE,
    ObjectType,
)
from .exceptions import (
    IbisApiError,
    IbisAuthError,
    IbisConnectionError,
    IbisError,
    raise_if_cancelled,
)
from .play import PlayClient
from .summaries import (
    parse_play_channel,
    parse_player_entries,
    parse_player_ref,
    pick_play_channel,
    pick_team_player,
    search_label,
)

_LOGGER = logging.getLogger(__name__)

CONF_SEARCH_TEXT: Final = "search_text"
CONF_CHOICE: Final = "choice"
CONF_PLAYER: Final = "player"
# Högst så många sökträffar får ett räknat antal matcher.
MAX_COUNTED: Final = 10


class InnebandyConfigFlow(ConfigFlow, domain=DOMAIN):
    """Tre steg: typ, sökning, val bland sökträffar."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> InnebandyOptionsFlow:
        return InnebandyOptionsFlow()

    def __init__(self) -> None:
        self._object_type: ObjectType = ObjectType.VENUE
        self._results: list[dict[str, Any]] = []
        self._client: IbisApiClient | None = None
        self._session: aiohttp.ClientSession | None = None
        self._match_counts: dict[int, int] = {}

    def _api(self) -> IbisApiClient:
        """Signerad klient, en per flöde (återanvänder token och session)."""
        if self._client is None:
            self._session = async_create_clientsession(self.hass, auto_cleanup=False)
            self._client = IbisApiClient(self._session, IbisAuth(self._session))
        return self._client

    @callback
    def async_remove(self) -> None:
        """Flödet är klart eller avbrutet: stäng sessionen."""
        if self._session is not None:
            if not self._session.closed:
                self.hass.async_create_task(
                    self._session.close(), "innebandy: stäng flödets session"
                )
            self._session = None
        self._client = None

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Byt hall/lag utan att ta bort integrationen."""
        entry = self._get_reconfigure_entry()
        self._object_type = ObjectType(entry.data[CONF_TYPE])
        if self._object_type is ObjectType.PLAYER:
            return await self.async_step_player()
        return await self.async_step_search()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._object_type = ObjectType(user_input[CONF_TYPE])
            if self._object_type is ObjectType.PLAYER:
                return await self.async_step_player()
            return await self.async_step_search()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_TYPE): SelectSelector(
                        SelectSelectorConfig(
                            options=[t.value for t in ObjectType],
                            translation_key="object_type",
                            mode=SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )

    async def async_step_search(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            search_text = str(user_input.get(CONF_SEARCH_TEXT, "")).strip()
            if not search_text:
                errors[CONF_SEARCH_TEXT] = "empty_search"
            else:
                try:
                    client = self._api()
                    if self._object_type is ObjectType.VENUE:
                        self._results = await client.search_venues(search_text)
                    else:
                        self._results = await client.search_teams(search_text)
                except IbisApiError as err:
                    _LOGGER.debug("Sökning misslyckades: HTTP %d", err.status)
                    errors["base"] = "search_failed"
                except (IbisConnectionError, IbisAuthError) as err:
                    _LOGGER.debug("Sökning misslyckades: %s", type(err).__name__)
                    errors["base"] = "cannot_connect"
                else:
                    _LOGGER.debug("Sökning gav %d träffar", len(self._results))
                    if self._results and self._object_type is ObjectType.VENUE:
                        await self._count_venue_matches(client)
                    if not self._results:
                        errors[CONF_SEARCH_TEXT] = "no_results"
                    else:
                        return await self.async_step_pick()

        return self.async_show_form(
            step_id="search",
            data_schema=vol.Schema({vol.Required(CONF_SEARCH_TEXT): str}),
            errors=errors,
        )

    async def async_step_player(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Namn, spelar-ID eller länk till spelarsidan.

        Ett namn söks upp och går vidare till valet bland träffar.
        """
        errors: dict[str, str] = {}
        if user_input is not None:
            text = str(user_input.get(CONF_PLAYER, "")).strip()
            player_id = parse_player_ref(text)
            if not text:
                errors[CONF_PLAYER] = "empty_search"
            elif player_id is None:
                try:
                    self._results = await self._api().search_players(text)
                except IbisApiError as err:
                    _LOGGER.debug("Sökning misslyckades: HTTP %d", err.status)
                    errors["base"] = "search_failed"
                except (IbisConnectionError, IbisAuthError) as err:
                    _LOGGER.debug("Sökning misslyckades: %s", type(err).__name__)
                    errors["base"] = "cannot_connect"
                else:
                    _LOGGER.debug("Sökning gav %d spelare", len(self._results))
                    if not self._results:
                        errors[CONF_PLAYER] = "no_results"
                    else:
                        return await self.async_step_pick()
            else:
                unique_id = f"{ObjectType.PLAYER}_{player_id}"
                await self.async_set_unique_id(unique_id)
                if (
                    self.source != SOURCE_RECONFIGURE
                    or self._get_reconfigure_entry().unique_id != unique_id
                ):
                    self._abort_if_unique_id_configured()
                try:
                    profile = await self._api().get_player(player_id)
                except IbisApiError as err:
                    _LOGGER.debug("Spelare kunde inte hämtas: HTTP %d", err.status)
                    errors["base"] = (
                        "not_found" if err.status == 404 else "cannot_connect"
                    )
                except (IbisConnectionError, IbisAuthError) as err:
                    _LOGGER.debug("Spelare kunde inte hämtas: %s", type(err).__name__)
                    errors["base"] = "cannot_connect"
                else:
                    data = {
                        CONF_TYPE: ObjectType.PLAYER.value,
                        CONF_OBJECT_ID: player_id,
                        CONF_OBJECT_NAME: profile.name,
                    }
                    if self.source == SOURCE_RECONFIGURE:
                        return self.async_update_reload_and_abort(
                            self._get_reconfigure_entry(),
                            unique_id=unique_id,
                            title=profile.name,
                            data=data,
                        )
                    return self.async_create_entry(title=profile.name, data=data)

        return self.async_show_form(
            step_id="player",
            data_schema=vol.Schema({vol.Required(CONF_PLAYER): str}),
            errors=errors,
            description_placeholders={
                "example_url": f"{STATS_BASE}/spelare/123456",
            },
        )

    async def _count_venue_matches(self, client: IbisApiClient) -> None:
        """Antal matcher i säsongen per hall, så att likadana namn går att
        skilja åt. Fel ger inget antal för den hallen."""
        ids = [
            int(r["ObjectID"]) for r in self._results[:MAX_COUNTED] if r.get("ObjectID")
        ]
        try:
            season = await client.get_current_season() or CURRENT_SEASON_ID
        except (IbisApiError, IbisConnectionError, IbisAuthError):
            season = CURRENT_SEASON_ID
        results = await asyncio.gather(
            *(client.get_venue_matches(season, venue_id) for venue_id in ids),
            return_exceptions=True,
        )
        raise_if_cancelled(results)
        self._match_counts = {
            venue_id: len(result)
            for venue_id, result in zip(ids, results, strict=True)
            if not isinstance(result, BaseException)
        }
        self._results.sort(
            key=lambda r: -self._match_counts.get(int(r.get("ObjectID") or 0), -1)
        )
        _LOGGER.debug("Matcher per sökträff: %s", sorted(self._match_counts.values()))

    async def async_step_pick(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        names = {
            str(r["ObjectID"]): str(r.get("Name") or r["ObjectID"]).strip()
            for r in self._results
            if r.get("ObjectID")
        }
        choices = {
            str(r["ObjectID"]): search_label(
                r, self._match_counts.get(int(r["ObjectID"]))
            )
            for r in self._results
            if r.get("ObjectID")
        }

        if user_input is not None:
            chosen = str(user_input[CONF_CHOICE])
            name = names.get(chosen)
            if name is None or not chosen.isdigit():
                errors["base"] = "invalid_choice"
            else:
                chosen_id = int(chosen)
                unique_id = f"{self._object_type}_{chosen_id}"
                await self.async_set_unique_id(unique_id)
                if (
                    self.source != SOURCE_RECONFIGURE
                    or self._get_reconfigure_entry().unique_id != unique_id
                ):
                    self._abort_if_unique_id_configured()
                validated: str | None
                try:
                    client = self._api()
                    if self._object_type is ObjectType.PLAYER:
                        validated = (await client.get_player(chosen_id)).name
                    elif self._object_type is ObjectType.VENUE:
                        validated = await client.validate_venue(chosen_id)
                    else:
                        season = await client.get_current_season()
                        validated = await client.validate_team(
                            season or CURRENT_SEASON_ID, chosen_id
                        )
                except IbisApiError as err:
                    _LOGGER.debug("Validering misslyckades: HTTP %d", err.status)
                    errors["base"] = (
                        "not_found" if err.status == 404 else "cannot_connect"
                    )
                except (IbisConnectionError, IbisAuthError) as err:
                    _LOGGER.debug("Validering misslyckades: %s", type(err).__name__)
                    errors["base"] = "cannot_connect"
                else:
                    data = {
                        CONF_TYPE: self._object_type.value,
                        CONF_OBJECT_ID: chosen_id,
                        CONF_OBJECT_NAME: name,
                    }
                    if validated is None:
                        errors["base"] = "not_found"
                    elif self.source == SOURCE_RECONFIGURE:
                        return self.async_update_reload_and_abort(
                            self._get_reconfigure_entry(),
                            unique_id=unique_id,
                            title=name,
                            data=data,
                        )
                    else:
                        return self.async_create_entry(title=name, data=data)

        return self.async_show_form(
            step_id="pick",
            data_schema=vol.Schema({vol.Required(CONF_CHOICE): vol.In(choices)}),
            errors=errors,
        )


class InnebandyOptionsFlow(OptionsFlow):
    """Alternativ: säsong, live-intervall, händelser och (för lag) spelare.
    Ändring laddar om entry."""

    _client: IbisApiClient | None = None
    _session: aiohttp.ClientSession | None = None

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        object_type = self.config_entry.data.get(CONF_TYPE)
        if object_type == ObjectType.PLAYER:
            return self.async_abort(reason="no_options")
        is_team = object_type == ObjectType.TEAM
        profile = POLL_PROFILES[ObjectType.TEAM]
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {"player": ""}
        options = self.config_entry.options
        players_text = ", ".join(str(p) for p in options.get(CONF_PLAYERS, []))

        if user_input is not None:
            data: dict[str, Any] = {CONF_SEASON_ID: user_input[CONF_SEASON_ID]}
            if is_team:
                data[CONF_LIVE_INTERVAL] = int(user_input[CONF_LIVE_INTERVAL])
                data[CONF_EVENTS] = bool(user_input[CONF_EVENTS])
                players_text = str(user_input.get(CONF_PLAYERS, ""))
                ids, names = parse_player_entries(players_text)
                for name in names:
                    error = await self._resolve_player(name, ids)
                    if error is not None:
                        errors[CONF_PLAYERS] = error
                        placeholders["player"] = name
                        break
                data[CONF_PLAYERS] = sorted(set(ids))
                data[CONF_PLAY] = bool(user_input.get(CONF_PLAY, False))
                channel = parse_play_channel(str(user_input.get(CONF_PLAY_CHANNEL, "")))
                if data[CONF_PLAY] and not channel and not errors:
                    channel, error = await self._find_play_channel()
                    if error is not None:
                        errors[CONF_PLAY_CHANNEL] = error
                data[CONF_PLAY_CHANNEL] = channel
            if not errors:
                return self.async_create_entry(data=data)

        schema: dict[Any, Any] = {
            vol.Required(
                CONF_SEASON_ID, default=options.get(CONF_SEASON_ID, SEASON_AUTO)
            ): vol.All(vol.Coerce(int), vol.Range(min=SEASON_AUTO)),
        }
        if is_team:
            # Hallar hämtas en gång per dygn: inget live-intervall eller händelser.
            schema[
                vol.Required(
                    CONF_LIVE_INTERVAL,
                    default=str(options.get(CONF_LIVE_INTERVAL, profile.live_interval)),
                )
            ] = SelectSelector(
                SelectSelectorConfig(
                    options=[str(v) for v in LIVE_INTERVAL_OPTIONS],
                    translation_key="live_interval",
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )
            schema[
                vol.Required(
                    CONF_EVENTS, default=options.get(CONF_EVENTS, profile.events)
                )
            ] = BooleanSelector()
            schema[vol.Optional(CONF_PLAYERS, default=players_text)] = str
            schema[
                vol.Required(CONF_PLAY, default=bool(options.get(CONF_PLAY, False)))
            ] = BooleanSelector()
            schema[
                vol.Optional(
                    CONF_PLAY_CHANNEL, default=str(options.get(CONF_PLAY_CHANNEL, ""))
                )
            ] = str
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def _find_play_channel(self) -> tuple[str, str | None]:
        """Lagets kanal på Innebandy Play, sökt på lagets namn."""
        name = str(self.config_entry.data.get(CONF_OBJECT_NAME, "")).strip()
        self._api()  # skapar sessionen
        if self._session is None:
            return "", "play_cannot_connect"
        try:
            results = await PlayClient(self._session).search_channels(name)
        except IbisError as err:
            _LOGGER.debug(
                "Sökning på Innebandy Play misslyckades: %s", type(err).__name__
            )
            return "", "play_cannot_connect"
        channel = pick_play_channel(results, name)
        if channel is None:
            _LOGGER.debug("Innebandy Play: %d kanaler, ingen entydig", len(results))
            return "", "play_channel_not_found"
        return channel, None

    async def _resolve_player(self, name: str, ids: list[int]) -> str | None:
        """Slå upp ett spelarnamn och lägg till ID:t. Felnyckel vid problem."""
        try:
            results = await self._api().search_players(name)
        except (IbisApiError, IbisConnectionError, IbisAuthError) as err:
            _LOGGER.debug("Spelarsökning misslyckades: %s", type(err).__name__)
            return "cannot_connect"
        team_name = str(self.config_entry.data.get(CONF_OBJECT_NAME, ""))
        player_id, candidates = pick_team_player(results, team_name)
        if player_id is not None:
            ids.append(player_id)
            return None
        return "player_ambiguous" if candidates > 1 else "player_not_found"

    def _api(self) -> IbisApiClient:
        """Klient för namnsökning, stängs när flödet är klart."""
        if self._client is None:
            self._session = async_create_clientsession(self.hass, auto_cleanup=False)
            self._client = IbisApiClient(self._session, IbisAuth(self._session))
        return self._client

    @callback
    def async_remove(self) -> None:
        """Flödet är klart eller avbrutet: stäng sessionen."""
        if self._session is not None:
            if not self._session.closed:
                self.hass.async_create_task(
                    self._session.close(), "innebandy: stäng flödets session"
                )
            self._session = None
        self._client = None
