"""Klient för Innebandy Play (Solidsport): sändningar, repriser och höjdpunkter.

API:et är publikt och kräver ingen inloggning eller signering. Det är inte
dokumenterat och kan ändras; fel här ska aldrig stoppa resten av
integrationen, så anroparen fångar IbisError och fortsätter utan Play-data.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Final

import aiohttp

from .const import PLAY_API, PLAY_ROOT_CHANNEL
from .exceptions import IbisApiError, IbisConnectionError
from .models import PlayGame
from .parsing import parse_play_games

_LOGGER = logging.getLogger(__name__)

PLAY_TIMEOUT: Final = aiohttp.ClientTimeout(total=15)
PER_PAGE: Final = 20
# Högst så många samtidiga anrop mot Play (klienten delas mellan lagen).
MAX_CONCURRENT_REQUESTS: Final = 2


class PlayClient:
    """Läser publika samlingar för en lagkanal på Innebandy Play."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session
        self._limit = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)

    async def _get(self, path: str, params: dict[str, str]) -> Any:
        url = f"{PLAY_API}{path}"
        try:
            async with (
                self._limit,
                self._session.get(
                    url,
                    params=params,
                    timeout=PLAY_TIMEOUT,
                    headers={"Accept": "application/json"},
                ) as resp,
            ):
                _LOGGER.debug("Play GET %s -> HTTP %d", path, resp.status)
                if resp.status != 200:
                    raise IbisApiError(resp.status, "play")
                try:
                    return await resp.json(content_type=None)
                except ValueError as err:
                    raise IbisApiError(resp.status, "ogiltig JSON") from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise IbisConnectionError(type(err).__name__) from err

    async def search_channels(self, query: str) -> list[dict[str, Any]]:
        """Lagkanaler vars namn matchar (t.ex. "Testklubb IF P2014 B")."""
        data = await self._get(
            "/search/general",
            {
                "query": query,
                "page": "1",
                "per_page": "30",
                "autocomplete": "false",
                "content_type": "channel",
                "filter": "team",
                "root_channel": PLAY_ROOT_CHANNEL,
                "external_system": "ibis_floorball",
            },
        )
        if not isinstance(data, list):
            return []
        return [r for r in data if isinstance(r, dict) and r.get("slug")]

    async def games(self, channel: str) -> list[PlayGame]:
        """Kanalens kommande och pågående matcher (med eller utan sändning)."""
        data = await self._get(
            "/timeline_objects/collections/games",
            {
                "company": channel,
                "page": "1",
                "per_page": str(PER_PAGE),
                "include_games_without_livestreams": "true",
            },
        )
        return parse_play_games(data)

    async def replays(self, channel: str) -> list[PlayGame]:
        """Kanalens repriser och höjdpunkter, senaste först."""
        data = await self._get(
            "/timeline_objects/collections/videos_and_replays",
            {"company": channel, "page": "1", "per_page": str(PER_PAGE)},
        )
        return parse_play_games(data)
