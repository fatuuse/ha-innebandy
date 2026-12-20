"""Kontroll mot det riktiga API:et (api.innebandy.se) med integrationens egen klient.

API:et är inte officiellt och kan ändras utan förvarning. Skriptet går igenom
de anrop integrationen gör och kontrollerar att svaren fortfarande går att
tolka: token och handskakning, signerade anrop, säsong, sökning, lag,
matcher, tabell, matchdetaljer och spelare.

Inga ID:n är hårdkodade; lag och spelare hittas via sökningen. Utskriften
innehåller bara antal, inga namn. Körs i CI (live-check.yml) eller lokalt:

    pip install aiohttp
    python scripts/live_check.py
"""

from __future__ import annotations

import asyncio
import sys
import types
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import aiohttp

# Importera integrationens moduler utan paketets __init__.py (som kräver
# Home Assistant), på samma sätt som tests/conftest.py.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
for name, path in (
    ("custom_components", ROOT / "custom_components"),
    ("custom_components.innebandy", ROOT / "custom_components" / "innebandy"),
):
    module = types.ModuleType(name)
    module.__path__ = [str(path)]
    sys.modules.setdefault(name, module)

from custom_components.innebandy.api import IbisApiClient
from custom_components.innebandy.auth import IbisAuth

# Vanliga sökord som alltid ger träffar.
TEAM_SEARCH = "IBK"
PLAYER_SEARCH = "Andersson"
MAX_TEAMS_TO_TRY = 10


class CheckFailed(Exception):
    """En kontroll misslyckades."""


async def step(name: str, check: Callable[[], Awaitable[str]]) -> None:
    """Kör en kontroll och skriv ut resultatet."""
    try:
        detail = await check()
    except Exception as err:  # allt ska rapporteras
        print(f"FEL  {name}: {type(err).__name__}: {err}")
        raise CheckFailed(name) from err
    print(f"OK   {name}: {detail}")


async def run(client: IbisApiClient) -> None:
    state: dict[str, Any] = {}

    async def season() -> str:
        state["season"] = await client.get_current_season()
        if not state["season"]:
            raise CheckFailed("ingen aktuell säsong")
        return f"säsong {state['season']}"

    async def team() -> str:
        hits = await client.search_teams(TEAM_SEARCH)
        if not hits:
            raise CheckFailed("sökningen gav inga lag")
        for hit in hits[:MAX_TEAMS_TO_TRY]:
            info = await client.team_info(state["season"], int(hit["ObjectID"]))
            if info.competitions:
                state["team_id"] = int(hit["ObjectID"])
                state["competitions"] = info.competitions
                return (
                    f"{len(hits)} träffar; lag med {len(info.competitions)} "
                    f"tävlingar och {len(info.players)} spelare"
                )
        raise CheckFailed(f"inget av {MAX_TEAMS_TO_TRY} lag har tävlingar")

    async def matches() -> str:
        found = await client.get_competition_matches(
            set(state["competitions"]), state["team_id"]
        )
        if not found:
            raise CheckFailed("inga matcher kunde tolkas")
        if not all(m.dt and m.title for m in found):
            raise CheckFailed("matcher saknar tid eller lag")
        state["finished"] = [m for m in found if m.is_finished]
        return f"{len(found)} matcher, {len(state['finished'])} spelade"

    async def standings() -> str:
        cid, name = next(iter(state["competitions"].items()))
        table = await client.get_standings(cid, name)
        return f"{len(table.rows)} rader (tom tabell är giltig)"

    async def detail() -> str:
        if not state["finished"]:
            return "ingen spelad match än, hoppas över"
        match = state["finished"][-1]
        result = await client.get_match_detail(match.match_id)
        return f"{len(result.goals)} mål, {len(result.penalties)} utvisningar"

    async def player() -> str:
        hits = await client.search_players(PLAYER_SEARCH)
        if not hits:
            raise CheckFailed("sökningen gav inga spelare")
        player_id = int(hits[0]["ObjectID"])
        profile = await client.get_player(player_id)
        career = await client.get_player_career(player_id)
        return (
            f"{len(hits)} träffar; {profile.matches} matcher, "
            f"{len(profile.licenses)} licenser, {len(career)} karriärrader"
        )

    await step("Säsong (token, handskakning, signering)", season)
    await step("Lag via sökning", team)
    await step("Lagets matcher", matches)
    await step("Tabell", standings)
    await step("Matchdetaljer", detail)
    await step("Spelare och karriär", player)


async def main() -> int:
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        client = IbisApiClient(session, IbisAuth(session))
        try:
            await run(client)
        except CheckFailed as err:
            print(f"\nKontrollen misslyckades vid: {err}")
            return 1
        finally:
            stats = client.stats
            print(
                f"\n{stats.requests} anrop, {stats.retries} omförsök, {stats.errors} fel"
            )
    print("Alla kontroller gick igenom.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
