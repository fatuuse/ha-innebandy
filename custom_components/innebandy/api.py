"""Tunn, typad API-klient för api.innebandy.se.

All parsing ligger i parsing.py och all beräkning i summaries.py –
den här klassen gör bara HTTP-anrop och returnerar parsade modeller.
Alla anrop mot /public/... signeras via auth.signed_headers() om
signing.py finns med; annars skickas bara Bearer-token.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import quote, urlsplit

import aiohttp

from .auth import IbisAuth
from .const import API_BASE, SEARCH_URL, SEASONS_URL, ObjectTypeId
from .exceptions import IbisApiError, IbisConnectionError
from .models import (
    CareerRow,
    Match,
    MatchDetail,
    PlayerProfile,
    PlayerStats,
    Standings,
    TeamInfo,
)
from .parsing import (
    parse_lineup_counts,
    parse_match_detail,
    parse_matches,
    parse_player,
    parse_player_career,
    parse_player_stats,
    parse_standings,
    parse_team_info,
)
from .summaries import filter_search_results, pick_current_season

_LOGGER = logging.getLogger(__name__)

# Ett vanligt efternamn ger hundratals träffar; listan i config flow begränsas.
MAX_PLAYER_RESULTS: Final = 50

# Statusar som försöks igen direkt i klienten. 500 är oftast ett fel i
# API:et som inte går över på en halv sekund; det räknas som tillfälligt
# (coordinatorn försöker snart igen) men görs inte om här.
RETRY_STATUSES: Final = frozenset({408, 429, 502, 503, 504})
TRANSIENT_RETRIES: Final = 3
TRANSIENT_BACKOFF: Final = 0.5
# Längsta väntan som respekteras från Retry-After (sekunder); längre värden
# kortas till detta.
MAX_RETRY_AFTER: Final = 30
# Högst så många samtidiga HTTP-anrop mot API:et, för alla poster
# tillsammans (klienten delas). Många hallar och lag som uppdateras samtidigt
# köar då i stället för att skicka allt på en gång.
MAX_CONCURRENT_REQUESTS: Final = 4
REQUEST_TIMEOUT: Final = aiohttp.ClientTimeout(total=30)
# GET-svar återanvänds så här länge (sekunder). Flera config entries som
# frågar efter samma sak samtidigt (t.ex. samma match eller tävling) gör då
# bara ett anrop. Kortare än det kortaste live-intervallet.
GET_CACHE_TTL: Final = 20
GET_CACHE_MAX: Final = 200
COMPETITIONS_TTL: Final = 24 * 3600  # sekunder; tävlingar och trupp ändras sällan,
# och hämtas ändå om efter varje match (refresh=True)

__all__ = ["ApiStats", "IbisApiClient", "IbisApiError", "IbisConnectionError"]


# Räknar anrop för en enskild uppdatering. Klienten delas mellan poster, så
# skillnaden i stats.requests skulle även ta med andra posters anrop som körs
# samtidigt. Uppgifter som skapas under uppdateringen ärver räknaren; ett
# anrop som delas via GET-cachen räknas hos den som faktiskt gjorde det.
_REQUEST_COUNTER: ContextVar[list[int] | None] = ContextVar(
    "innebandy_request_counter", default=None
)


@contextmanager
def count_requests() -> Iterator[list[int]]:
    """Räkna HTTP-anrop som görs inom blocket (counter[0])."""
    counter = [0]
    token = _REQUEST_COUNTER.set(counter)
    try:
        yield counter
    finally:
        _REQUEST_COUNTER.reset(token)


def _error_code(text: str) -> str | None:
    """Felkoden ur ett JSON-felsvar (t.ex. {"Error": "signature_refresh"}),
    bara för loggning."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if isinstance(data, dict):
        for key in ("Error", "error", "Code", "code"):
            if isinstance(value := data.get(key), str):
                return value[:50]
    return None


@dataclass(slots=True)
class ApiStats:
    """Räknare för diagnostik. Innehåller aldrig token, body eller ID:n."""

    requests: int = 0
    retries: int = 0
    signature_refreshes: int = 0
    errors: int = 0
    last_status: int | None = None
    last_error: str | None = None
    last_duration_ms: int | None = None
    cache_hits: int = 0


def _describe(data: Any) -> str:
    """Kort beskrivning av ett svar för debugloggen (inga värden)."""
    if isinstance(data, list):
        return f"lista med {len(data)} poster"
    if isinstance(data, dict):
        return f"objekt med nycklar {sorted(data)[:10]}"
    return type(data).__name__


TEAM_FIELDS: Final = (
    "HomeTeam",
    "HomeTeamShortName",
    "AwayTeam",
    "AwayTeamShortName",
    "AgeCategoryName",
    "CategoryName",
    "CompetitionName",
)


def _log_team_fields(raw_matches: list[Any], logged: set[str]) -> None:
    """Debug: visa lagfälten i första matchen (offentliga lag- och
    tävlingsnamn), en gång per tävling och körning."""
    if not _LOGGER.isEnabledFor(logging.DEBUG) or not raw_matches:
        return
    first = raw_matches[0] if isinstance(raw_matches[0], dict) else {}
    key = str(first.get("CompetitionName") or "")
    if key in logged:
        return
    logged.add(key)
    _LOGGER.debug(
        "Lagfält i första matchen: %s", {k: first.get(k) for k in TEAM_FIELDS}
    )


def _retry_after(value: str | None) -> float | None:
    """Sekunder ur Retry-After (bara sekundformen), högst MAX_RETRY_AFTER."""
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    return min(max(seconds, 0.0), MAX_RETRY_AFTER)


def _require_list(data: Any, what: str) -> list[Any]:
    """API:et ska svara med en lista. Annan form ger fel i stället för att
    tyst bli en tom lista (som annars kan ta bort alla matcher)."""
    _LOGGER.debug("%s: %s", what, _describe(data))
    if not isinstance(data, list):
        raise IbisApiError(200, f"unexpected response for {what}: {_describe(data)}")
    return data


def _encode_query(params: dict[str, str]) -> str:
    """URL-koda query med %20 för mellanslag (samma som webbklienten)."""
    return "&".join(
        f"{quote(key, safe='$')}={quote(value, safe='$')}"
        for key, value in params.items()
    )


class IbisApiClient:
    """HTTP-klient. Entity-klasser får aldrig anropa denna direkt –
    endast coordinatorn och config_flow (vid validering/sökning)."""

    def __init__(self, session: aiohttp.ClientSession, auth: IbisAuth) -> None:
        self._session = session
        self._auth = auth
        self.stats = ApiStats()
        self._cache: dict[str, tuple[float, Any]] = {}
        self._logged_competitions: set[str] = set()
        self._logged_season: int | None = None
        self._logged_matches: set[int] = set()
        self._inflight: dict[str, asyncio.Future[Any]] = {}
        self._limit = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
        self._teams: dict[tuple[int, int], tuple[float, TeamInfo]] = {}

    @property
    def auth(self) -> IbisAuth:
        """Auth-objektet (för diagnostik)."""
        return self._auth

    async def _request(
        self,
        method: str,
        url: str,
        *,
        body: dict[str, Any] | None = None,
    ) -> Any:
        """Signerat anrop. Nätverksfel och timeouts blir IbisConnectionError."""
        try:
            return await self._request_once(method, url, body=body)
        except (aiohttp.ClientError, TimeoutError) as err:
            self.stats.errors += 1
            self.stats.last_error = type(err).__name__
            _LOGGER.debug("%s %s: nätverksfel %s", method, url, type(err).__name__)
            raise IbisConnectionError(str(err)) from err

    async def _request_once(
        self,
        method: str,
        url: str,
        *,
        body: dict[str, Any] | None = None,
    ) -> Any:
        """Förnyar token + handshake en gång vid 401 och försöker igen
        med backoff vid tillfälliga fel (408/429/502/503/504, Retry-After
        respekteras).

        Bara själva HTTP-anropet räknas mot MAX_CONCURRENT_REQUESTS; väntan
        (backoff) och tokenförnyelse håller inte en plats i kön.

        Förnyelsen och omförsöken räknas var för sig, så en förnyelse tar
        inte ett av omförsöken vid tillfälliga fel.
        """
        body_str = "" if body is None else json.dumps(body)
        split = urlsplit(url)
        path = split.path + ("?" + split.query if split.query else "")

        refreshed = False
        retries = 0
        while True:
            # Före varje försök: tokenet kan ha gått ut under backoff eller
            # medan anropet väntade på en plats i kön.
            await self._auth.ensure_token()
            async with self._limit:
                result = await self._send(method, url, path, body_str)
            status, payload, retry_after, generation = result
            if status == 401 and not refreshed:
                # Statuskoden räcker: oavsett hur API:et formulerar felet
                # (signature_refresh, utgånget token …) är botemedlet ett
                # nytt token + handshake, och det görs bara en gång. Har ett
                # annat anrop redan förnyat sedan detta signerades görs inget.
                self.stats.signature_refreshes += 1
                _LOGGER.debug(
                    "HTTP 401 (%s) – förnyar token",
                    _error_code(payload) or "okänd orsak",
                )
                await self._auth.refresh(generation)
                refreshed = True
                continue
            if status == 404:
                return None
            retryable = status == 0 or status in RETRY_STATUSES
            if retryable and retries < TRANSIENT_RETRIES:
                delay = TRANSIENT_BACKOFF * (2**retries)
                if retry_after is not None:
                    delay = max(delay, retry_after)
                retries += 1
                self.stats.retries += 1
                _LOGGER.debug(
                    "%s för %s – försök %d om %.1fs",
                    "Ogiltig JSON" if status == 0 else f"HTTP {status}",
                    path,
                    retries + 1,
                    delay,
                )
                await asyncio.sleep(delay)
                continue
            if status == 0:
                self.stats.errors += 1
                self.stats.last_error = "ogiltig JSON"
                # Ogiltig JSON brukar vara en proxy eller ett avbrutet svar,
                # inte ett bestående fel: försök igen snart.
                err = IbisApiError(200, "ogiltig JSON")
                err.transient = True
                raise err
            if status >= 400:
                self.stats.errors += 1
                self.stats.last_error = f"HTTP {status}"
                _LOGGER.debug("HTTP %d för %s: %s", status, path, str(payload)[:200])
                raise IbisApiError(status, str(payload))
            return payload

    async def _send(
        self, method: str, url: str, path: str, body_str: str
    ) -> tuple[int, Any, float | None, int]:
        """Ett HTTP-anrop. Ger (status, data, retry_after, generation).

        status 0 betyder 200 med ogiltig JSON. Vid fel är data svarstexten.
        generation är tokenets generation när anropet signerades.
        """
        generation = self._auth.generation
        headers = self._auth.signed_headers(method, path, body_str)
        if body_str:
            headers["Content-Type"] = "application/json"
        started = time.monotonic()
        self.stats.requests += 1
        if (counter := _REQUEST_COUNTER.get()) is not None:
            counter[0] += 1
        async with self._session.request(
            method,
            url,
            headers=headers,
            data=body_str.encode("utf-8") or None,
            timeout=REQUEST_TIMEOUT,
        ) as resp:
            duration_ms = int((time.monotonic() - started) * 1000)
            self.stats.last_status = resp.status
            self.stats.last_duration_ms = duration_ms
            _LOGGER.debug(
                "%s %s -> HTTP %d (%d ms, signerad=%s)",
                method,
                path,
                resp.status,
                duration_ms,
                "X-Signature" in headers,
            )
            if resp.status == 404:
                return 404, None, None, generation
            if not resp.ok:
                return (
                    resp.status,
                    await resp.text(),
                    _retry_after(resp.headers.get("Retry-After")),
                    generation,
                )
            try:
                # content_type=None: en proxy kan svara 200 med HTML eller
                # fel Content-Type; det ska inte bli ett krasch.
                return resp.status, await resp.json(content_type=None), None, generation
            except ValueError:
                return 0, None, None, generation

    def _url_with_query(self, url: str, params: dict[str, str] | None = None) -> str:
        if not params:
            return url
        encoded = _encode_query(params)
        separator = "&" if urlsplit(url).query else "?"
        return f"{url}{separator}{encoded}"

    async def _get(self, url: str, *, params: dict[str, str] | None = None) -> Any:
        """GET med kort cache och delning av pågående anrop.

        Ett svar som är yngre än GET_CACHE_TTL återanvänds, och om samma
        URL redan hämtas väntar anroparen på det anropet i stället för att
        göra ett nytt. Fel och 404 cachas inte.
        """
        full = self._url_with_query(url, params)
        cached = self._cache.get(full)
        if cached and time.monotonic() - cached[0] < GET_CACHE_TTL:
            self.stats.cache_hits += 1
            return cached[1]
        task = self._inflight.get(full)
        if task is not None:
            self.stats.cache_hits += 1
        else:
            task = asyncio.ensure_future(self._request("GET", full))
            self._inflight[full] = task
            task.add_done_callback(lambda done: self._finish_get(full, done))
        # shield: en anropare som avbryts (t.ex. en omladdning) avbryter inte
        # anropet för de andra som väntar på samma URL. Uppgiften själv
        # cachar svaret och tar bort sig ur _inflight när den är klar, så ett
        # nytt anrop under tiden väntar på den i stället för att starta ett
        # till.
        return await asyncio.shield(task)

    def _finish_get(self, url: str, task: asyncio.Future[Any]) -> None:
        """Klar GET: avregistrera (om det fortfarande är samma uppgift) och
        cacha svaret. Fel läses ut så att asyncio inte varnar när alla
        väntande avbrutits."""
        if self._inflight.get(url) is task:
            del self._inflight[url]
        if task.cancelled():
            return
        if task.exception() is not None:
            return
        data = task.result()
        # 404 (None) cachas inte: ett nyss skapat lag eller en hall ska
        # hittas direkt, inte först när cachen gått ut.
        if data is not None:
            self._store(url, data)

    def _store(self, url: str, data: Any) -> None:
        now = time.monotonic()
        self._cache[url] = (now, data)
        if len(self._cache) > GET_CACHE_MAX:
            self._cache = {
                k: v for k, v in self._cache.items() if now - v[0] < GET_CACHE_TTL
            }

    async def get_current_season(self) -> int | None:
        """Aktuellt säsongs-ID, eller None om det inte kan avgöras."""
        season = pick_current_season(await self._get(SEASONS_URL))
        # Klienten delas mellan poster: logga bara när värdet ändras.
        if season != self._logged_season:
            self._logged_season = season
            _LOGGER.debug("Aktuell säsong enligt API: %s", season)
        return season

    async def get_match_detail(self, match_id: int) -> MatchDetail:
        """Mål, utvisningar och skott för en match (matches/{id}).

        /matcheventtypes finns inte (404); mål känns igen på att ställningen
        ökar och utvisningar på PenaltyCode.
        """
        data = await self._get(f"{API_BASE}/public/matches/{match_id}")
        self._log_event_fields(match_id, data)
        return parse_match_detail(data)

    async def get_lineup_counts(self, match_id: int) -> tuple[int, int]:
        """Antal inlagda spelare (hemma, borta) i matchens laguppställning."""
        data = await self._get(f"{API_BASE}/public/matches/{match_id}/lineups")
        return parse_lineup_counts(data)

    def _log_event_fields(self, match_id: int, data: Any) -> None:
        """Debug: fälten i matchens första händelse, en gång per match
        (visar vilket fält som anger laget)."""
        if not _LOGGER.isEnabledFor(logging.DEBUG) or match_id in self._logged_matches:
            return
        events = data.get("Events") if isinstance(data, dict) else None
        if (
            not isinstance(events, list)
            or not events
            or not isinstance(events[0], dict)
        ):
            return
        self._logged_matches.add(match_id)
        first = events[0]
        _LOGGER.debug(
            "Händelsefält i match: %s; lag: %s",
            sorted(first)[:40],
            {
                k: first.get(k)
                for k in ("MatchTeamName", "IsHomeTeam", "MatchTeamID", "TeamID")
            },
        )

    async def get_standings(self, competition_id: int, name: str) -> Standings:
        data = await self._get(
            f"{API_BASE}/public/competitions/{competition_id}/standings"
        )
        table = parse_standings(data, competition_id, name)
        rows = data.get("StandingsRows") if isinstance(data, dict) else None
        first = rows[0] if isinstance(rows, list) and rows else None
        _LOGGER.debug(
            "competition %s standings: %s, StandingsRows: %s, nycklar i första"
            " raden: %s, %d rader tolkade",
            competition_id,
            _describe(data),
            _describe(rows),
            sorted(first)[:20] if isinstance(first, dict) else None,
            len(table.rows),
        )
        return table

    async def get_player_stats(
        self, competition_ids: list[int], player_ids: set[int]
    ) -> dict[int, PlayerStats]:
        """Statistik för valda spelare, summerad över tävlingarna."""
        raws = await asyncio.gather(
            *(
                self._get(f"{API_BASE}/public/competitions/{cid}/playerstatistics")
                for cid in competition_ids
            )
        )
        for cid, raw in zip(competition_ids, raws, strict=True):
            _LOGGER.debug("competition %s playerstatistics: %s", cid, _describe(raw))
        return parse_player_stats(list(raws), player_ids)

    async def get_competition_matches(
        self, competition_ids: set[int], team_id: int
    ) -> list[Match]:
        """Lagets matcher i utvalda tävlingar (competitions/{id}/matches).

        Används kring och under match i stället för livematches, som inte
        finns i det publika API:et (svarar 404).
        """
        results = await asyncio.gather(
            *(
                self._get(f"{API_BASE}/public/competitions/{cid}/matches")
                for cid in sorted(competition_ids)
            )
        )
        raw = [
            m
            for data in results
            for m in data or []
            if team_id in (m.get("HomeTeamID"), m.get("AwayTeamID"))
        ]
        return parse_matches(raw)

    async def search_venues(self, name: str) -> list[dict[str, Any]]:
        return await self._search(name, ObjectTypeId.VENUE)

    async def search_teams(self, name: str) -> list[dict[str, Any]]:
        return await self._search(name, ObjectTypeId.TEAM)

    async def search_players(self, name: str) -> list[dict[str, Any]]:
        """Spelare; ObjectID är PlayerID. Senast aktiva först (API:ets ordning)."""
        return (await self._search(name, ObjectTypeId.PERSON))[:MAX_PLAYER_RESULTS]

    async def _search(
        self, name: str, object_type: ObjectTypeId
    ) -> list[dict[str, Any]]:
        """POST /public/search med {"Query": ..., "IncludeExtendedInformation": true}.

        GET mot search ger 405 (Method Not Allowed) – endpointet tar emot
        söktermen i JSON-body och $filter i querysträngen.
        """
        url = self._url_with_query(
            SEARCH_URL, {"$filter": f"ObjectTypeID eq {object_type.value}"}
        )
        data = await self._request(
            "POST", url, body={"Query": name, "IncludeExtendedInformation": True}
        )
        if not isinstance(data, list):
            return []
        results = [r for r in data if isinstance(r, dict)]
        filtered = filter_search_results(results, name)
        _LOGGER.debug(
            "Sökning: %d träffar från API, %d efter filter", len(results), len(filtered)
        )
        return filtered

    async def validate_venue(self, venue_id: int) -> str | None:
        data = await self._get(f"{API_BASE}/public/venues/{venue_id}")
        return data.get("Name") if data else None

    async def get_player(self, player_id: int) -> PlayerProfile:
        """GET /public/players/{id}. Saknad spelare ger IbisApiError(404)."""
        raw = await self._get(f"{API_BASE}/public/players/{player_id}")
        profile = parse_player(raw)
        if profile is None:
            raise IbisApiError(404, "player not found")
        _LOGGER.debug(
            "Spelare %d: %d matcher, %d licenser",
            player_id,
            profile.matches,
            len(profile.licenses),
        )
        return profile

    async def get_player_career(self, player_id: int) -> tuple[CareerRow, ...]:
        """GET /public/players/{id}/career. Saknas den blir det en tom tuple."""
        raw = await self._get(f"{API_BASE}/public/players/{player_id}/career")
        career = parse_player_career(raw)
        _LOGGER.debug("Spelare %d: %d karriärrader", player_id, len(career))
        return career

    async def validate_team(self, season_id: int, team_id: int) -> str | None:
        data = await self._get(f"{API_BASE}/public/seasons/{season_id}/teams/{team_id}")
        return data.get("Name") if data else None

    async def get_venue_matches(self, season_id: int, venue_id: int) -> list[Match]:
        url = f"{API_BASE}/public/seasons/{season_id}/venues/{venue_id}/matches"
        data = await self._get(url)
        if data is None:
            raise IbisApiError(404, "venue not found")
        raw = _require_list(data, "venue matches")
        _log_team_fields(raw, self._logged_competitions)
        return parse_matches(raw)

    async def team_info(
        self, season_id: int, team_id: int, *, refresh: bool = False
    ) -> TeamInfo:
        """Lagobjektet (tävlingar, trupp, ledare), cachat i COMPETITIONS_TTL.

        refresh=True hämtar på nytt (t.ex. efter slutsignal, när spelarnas
        mål och poäng har ändrats).
        """
        key = (season_id, team_id)
        cached = self._teams.get(key)
        if not refresh and cached and time.monotonic() - cached[0] < COMPETITIONS_TTL:
            return cached[1]
        team = await self._get(f"{API_BASE}/public/seasons/{season_id}/teams/{team_id}")
        if team is None:
            raise IbisApiError(404, "team not found")
        info = parse_team_info(team)
        self._teams[key] = (time.monotonic(), info)
        _LOGGER.debug(
            "Lag har %d tävlingar, %d spelare, %d ledare (cachas %ds)",
            len(info.competitions),
            len(info.players),
            len(info.leaders),
            COMPETITIONS_TTL,
        )
        return info

    async def team_competitions(self, season_id: int, team_id: int) -> dict[int, str]:
        """Lagets tävlingar (ID → namn)."""
        return (await self.team_info(season_id, team_id)).competitions

    async def get_team_matches(self, season_id: int, team_id: int) -> list[Match]:
        """Lagets matcher, via lagets tävlingar.

        Endpointet /public/seasons/{s}/teams/{t}/matches finns inte (404).
        Lagobjektet innehåller "Competitions" – hämta competitions/{id}/matches
        parallellt och behåll matcher där laget är hemma- eller bortalag.
        Saknat lag ger IbisApiError(404), inte en tom lista.
        """
        ids = list(await self.team_competitions(season_id, team_id))
        results = await asyncio.gather(
            *(self._get(f"{API_BASE}/public/competitions/{cid}/matches") for cid in ids)
        )
        seen: set[int] = set()
        unique: list[dict[str, Any]] = []
        for cid, data in zip(ids, results, strict=True):
            _LOGGER.debug("competition %s matches: %s", cid, _describe(data))
            for raw in data or []:
                mid = raw.get("MatchID")
                if mid is None or mid in seen:
                    continue
                if team_id in (raw.get("HomeTeamID"), raw.get("AwayTeamID")):
                    seen.add(mid)
                    unique.append(raw)
        _log_team_fields(unique, self._logged_competitions)
        return parse_matches(unique)
