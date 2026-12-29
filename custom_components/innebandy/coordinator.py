"""DataUpdateCoordinator – enda plats där API-anrop och beräkning sker."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, TypeVar

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import IbisApiClient, count_requests
from .const import (
    CURRENT_SEASON_ID,
    DOMAIN,
    EMPTY_STANDINGS_RECHECK,
    EVENT_MATCH_CHANGED,
    EVENT_MATCH_EVENT,
    LINEUP_RECHECK,
    PLAY_LIVE_INTERVAL,
    POLL_INTERVAL_IDLE,
    POLL_INTERVAL_MIN,
    POLL_PROFILES,
    SEASON_AUTO,
    SEASON_CHECK_INTERVAL,
    SLOW_REFRESH_INTERVAL,
    SLOW_RETRY_INTERVAL,
    EventType,
    ObjectType,
)
from .dedupe import EventDeduplicator, change_key, event_key
from .exceptions import (
    IbisApiError,
    IbisError,
    raise_if_cancelled,
    retry_interval,
)
from .models import (
    IbisData,
    IbisEvent,
    Match,
    MatchChange,
    MatchDetail,
    PlayerStats,
    PlayGame,
    Standings,
    TeamInfo,
)
from .play import PlayClient
from .shared import sync_handshake_issue, update_failed
from .summaries import (
    active_competition_ids,
    build_ibis_data,
    detail_due,
    goal_events,
    is_active,
    lineup_event,
    lineup_matches,
    link_play_games,
    match_url,
    merge_by_id,
    newly_finished,
    next_lineup_check,
    next_update_seconds,
    own_lineup_count,
    penalty_events,
    play_events,
    schedule_changes,
    season_replays,
    standings_due,
    started_lineup_matches,
    stats_url,
    status_events,
    with_class_codes,
)

if TYPE_CHECKING:
    from .runtime import InnebandyConfigEntry

_LOGGER = logging.getLogger(__name__)

_T = TypeVar("_T")


class IbisCoordinator(DataUpdateCoordinator[IbisData]):
    """Hämtar all data och förbereder det entities behöver.

    Entity-klasser får aldrig anropa IbisApiClient själva – all I/O och
    all filtrering/sortering sker här (eller i summaries.py).

    Tre nivåer:
    - matcher: var 15:e minut, var 30:e sekund kring och under match
      (lag: bara tävlingarna med aktiv match),
    - matchdetaljer (mål, utvisningar, skott): för pågående matcher,
    - tabell och spelarstatistik (lag): var 6:e timme och efter slutsignal.
    """

    config_entry: InnebandyConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: InnebandyConfigEntry,
        client: IbisApiClient,
        object_type: ObjectType,
        object_id: int,
        object_name: str,
        season_id: int = SEASON_AUTO,
        players: frozenset[int] = frozenset(),
        live_interval: int | None = None,
        events_enabled: bool | None = None,
        dedupe: EventDeduplicator | None = None,
        play: PlayClient | None = None,
        play_channel: str | None = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=POLL_INTERVAL_IDLE),
        )
        self.client = client
        self.object_type = object_type
        self.object_id = object_id
        self.team_id = object_id if object_type is ObjectType.TEAM else None
        # Namn från API:et kan ha avslutande mellanslag (även i redan skapade poster).
        self.object_name = object_name.strip()
        self._season_option = season_id
        self.season_id = season_id or CURRENT_SEASON_ID
        self.player_ids = players
        self.profile = POLL_PROFILES[object_type]
        self.live_interval = live_interval or self.profile.live_interval
        self.events_enabled = (
            self.profile.events if events_enabled is None else events_enabled
        )
        self._polls_since_detail: dict[int, int] = {}
        # Innebandy Play (valfritt, bara lag): sändningar och höjdpunkter.
        self._play = play if play_channel else None
        self.play_channel = play_channel
        self._play_games: list[PlayGame] = []
        self._play_replays: list[PlayGame] | None = None  # None = aldrig hämtat
        self._play_fetched_at = 0.0
        self._play_links: dict[int, PlayGame] = {}
        self._play_events: list[IbisEvent] = []
        # Laguppställning: egna spelare per match-ID, när det kontrollerades
        # och vilka matcher som redan fått en påminnelse.
        self._lineups: dict[int, int] = {}
        self._lineup_checked: dict[int, float] = {}
        self._lineup_warned: set[int] = set()
        self._lineup_final: set[int] = set()
        self._lineup_events: list[IbisEvent] = []
        self._not_found_issue_id = f"object_not_found_{entry.entry_id}"

        self._last_full_fetch = 0.0
        # När automatisk säsong ska kontrolleras igen (monotonic), None = aldrig.
        self._season_due_at: float | None = None
        # Satt efter säsongsbyte: tabellsensorer från förra säsongen tas bort
        # när den nya säsongens tabeller har hämtats.
        self._prune_standings = False
        # Tävlings-ID → när tabellen senast var tom (monotonic).
        self._empty_standings: dict[int, float] = {}
        # Match-ID → pågående period enligt skickade statushändelser.
        self._periods: dict[int, int] = {}
        self._slow_fetched_at: float | None = None
        self._standings: dict[int, Standings] = {}
        self._player_stats: dict[int, PlayerStats] = {}
        self._team_info: TeamInfo | None = None
        self._slow_failed = False
        self._details: dict[int, MatchDetail] = {}
        # Händelse-ID:n som redan skickats. Vid första uppdateringen efter
        # start markeras befintliga händelser som sedda utan att skickas, så
        # att en omstart mitt i en match inte ger en flod av notiser.
        self._seen_event_ids: set[int] = set()
        # Händelser från senaste uppdateringen, för händelseentiteten.
        self.new_events: tuple[IbisEvent, ...] = ()
        self._dedupe = dedupe or EventDeduplicator()
        self.new_changes: tuple[MatchChange, ...] = ()

    async def _async_setup(self) -> None:
        """Körs en gång före första uppdateringen."""
        if self._season_option == SEASON_AUTO:
            self.season_id = await self._fetch_season() or CURRENT_SEASON_ID
            _LOGGER.debug("%s: använder säsong %d", self.object_type, self.season_id)
        if self.client.auth.signing_available:
            ir.async_delete_issue(self.hass, DOMAIN, "signing_missing")
            return
        _LOGGER.warning("signing.py saknas – API:et avvisar osignerade anrop")
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            "signing_missing",
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="signing_missing",
        )

    async def _fetch_season(self) -> int | None:
        """Aktuell säsong från API:et och när den ska kontrolleras nästa gång."""
        try:
            season = await self.client.get_current_season()
        except IbisError as err:
            _LOGGER.debug("Säsong kunde inte hämtas: %s", type(err).__name__)
            season = None
        delay = SEASON_CHECK_INTERVAL if season else SLOW_RETRY_INTERVAL
        self._season_due_at = time.monotonic() + delay
        return season

    async def _refresh_season_if_due(self) -> None:
        """Byt till ny säsong när API:et har bytt (automatisk säsong)."""
        if self._season_due_at is None or time.monotonic() < self._season_due_at:
            return
        season = await self._fetch_season()
        if not season or season == self.season_id:
            return
        _LOGGER.debug("Ny säsong %d (tidigare %d)", season, self.season_id)
        self.season_id = season
        # Allt som hör till förra säsongen hämtas om.
        self._last_full_fetch = 0.0
        self._slow_fetched_at = None
        self._standings = {}
        self._player_stats = {}
        self._team_info = None
        self._details = {}
        self._prune_standings = True
        self._empty_standings = {}
        self._update_device_url()

    async def _update_play(
        self, matches: list[Match], *, refresh_replays: bool, active: bool
    ) -> None:
        """Sändningar och höjdpunkter från Innebandy Play.

        Matcherna hämtas med tabellen (en gång per dygn och efter match) och
        högst var PLAY_LIVE_INTERVAL kring och under match; repriserna med
        tabellen. Fel här stoppar aldrig resten av uppdateringen.
        """
        self._play_events = []
        if self._play is None or not self.play_channel:
            return
        now = time.monotonic()
        first = self._play_replays is None
        due = (
            first
            or refresh_replays
            or (active and now - self._play_fetched_at >= PLAY_LIVE_INTERVAL)
        )
        if not due:
            return
        previous_games = self._play_games
        previous_replays = self._play_replays
        try:
            games = await self._play.games(self.play_channel)
            replays = (
                await self._play.replays(self.play_channel)
                if first or refresh_replays
                else previous_replays or []
            )
        except IbisError as err:
            _LOGGER.debug("Innebandy Play kunde inte hämtas: %s", type(err).__name__)
            return
        self._play_fetched_at = now
        self._play_games = games
        self._play_replays = replays
        self._play_links = link_play_games(matches, [*games, *replays])
        self._play_events = play_events(
            previous_games,
            games,
            previous_replays,
            replays,
            self._play_links,
            matches,
        )
        _LOGGER.debug(
            "Innebandy Play: %d matcher (%d live), %d repriser, %d kopplade",
            len(games),
            sum(g.is_live for g in games),
            len(replays),
            len(self._play_links),
        )

    def _known_periods(self) -> dict[int, int]:
        """Pågående period per match: från statushändelser, annars högsta
        period bland matchens mål och utvisningar."""
        periods = dict(self._periods)
        for match_id, detail in self._details.items():
            seen = [g.period for g in detail.goals] + [
                p.period for p in detail.penalties
            ]
            if seen:
                periods[match_id] = max(periods.get(match_id, 0), *seen)
        return periods

    @callback
    def _remove_old_standings(self) -> None:
        """Ta bort tabellsensorer för tävlingar som inte finns i nya säsongen."""
        registry = er.async_get(self.hass)
        prefix = f"{self.config_entry.entry_id}_standings_"
        current = {f"{prefix}{cid}" for cid in self._standings}
        for entity in er.async_entries_for_config_entry(
            registry, self.config_entry.entry_id
        ):
            if entity.unique_id.startswith(prefix) and entity.unique_id not in current:
                _LOGGER.debug(
                    "Tar bort tabellsensor från förra säsongen: %s", entity.entity_id
                )
                registry.async_remove(entity.entity_id)

    @callback
    def _update_device_url(self) -> None:
        """Länken Besök pekar på aktuell säsong."""
        registry = dr.async_get(self.hass)
        device = registry.async_get_device(
            identifiers={(DOMAIN, self.config_entry.entry_id)}
        )
        if device is not None:
            registry.async_update_device(
                device.id,
                configuration_url=stats_url(
                    self.object_type, self.season_id, self.object_id
                ),
            )

    # ------------------------------------------------------------ update

    async def _async_update_data(self) -> IbisData:
        with count_requests() as calls:
            try:
                return await self._update(calls)
            except UpdateFailed:
                # Utan aktuell lagdata får hallen skicka händelserna i stället.
                self._dedupe.remove_entry(self.config_entry.entry_id)
                raise
            finally:
                sync_handshake_issue(self.hass, self.client.auth)

    async def _update(self, calls: list[int]) -> IbisData:
        """En uppdatering; calls räknar postens egna HTTP-anrop."""
        await self._refresh_season_if_due()
        previous = self.data.matches if self.data else ()
        now = dt_util.utcnow()
        try:
            matches = await self._fetch_matches(previous, now)
            if self.object_type is ObjectType.VENUE:
                matches = [with_class_codes(m) for m in matches]
        except IbisError as err:
            if isinstance(err, IbisApiError) and err.status == 404:
                self._create_not_found_issue()
            self._schedule_retry(err)
            raise update_failed(err) from err

        ir.async_delete_issue(self.hass, DOMAIN, self._not_found_issue_id)
        if self.team_id is not None:
            self._dedupe.set_team_matches(
                self.config_entry.entry_id, (m.match_id for m in matches)
            )

        await self._update_details(previous, matches)
        slow_done = self._slow_due(previous, matches)
        if slow_done:
            await self._update_slow_data(refresh_team=newly_finished(previous, matches))
            if self._prune_standings and not self._slow_failed:
                self._prune_standings = False
                self._remove_old_standings()
        active = any(is_active(m, now) for m in matches)
        await self._update_play(matches, refresh_replays=slow_done, active=active)
        await self._update_lineups(matches, now)

        data = build_ibis_data(
            matches,
            now,
            team_id=self.team_id,
            team_name=self.object_name if self.team_id is not None else None,
            details=self._details,
            standings=self._standings,
            players=self._player_stats,
            team_info=self._team_info,
            play_links=self._play_links,
            play_replays=season_replays(self._play_replays or (), matches),
            lineups=self._lineups,
        )
        self._fire_events(previous, matches)
        interval = next_update_seconds(
            matches,
            now,
            self.live_interval,
            self.profile.near,
            self.profile.far,
            self.profile.live_polling,
        )
        lineup_in = next_lineup_check(matches, self.team_id, now)
        if lineup_in is not None:
            interval = int(max(POLL_INTERVAL_MIN, min(interval, lineup_in)))
        # Saknas spelare: kontrollera igen efter LINEUP_RECHECK, även när det
        # annars är ett dygn mellan uppdateringarna.
        if any(
            players == 0 and mid not in self._lineup_final
            for mid, players in self._lineups.items()
        ):
            interval = min(interval, LINEUP_RECHECK)
        self.update_interval = timedelta(seconds=interval)
        _LOGGER.debug(
            "%s: %d matcher, %d kommande, live=%s, aktiv=%s, %d anrop, nästa om %ds",
            self.object_type,
            len(data.matches),
            data.upcoming_count,
            data.live_match is not None,
            active,
            calls[0],
            interval,
        )
        return data

    async def _fetch_matches(
        self, previous: tuple[Match, ...], now: datetime
    ) -> list[Match]:
        """Full hämtning, eller för lag kring/under match bara tävlingarna
        med en aktiv match (oftast ett anrop i stället för ett per tävling).

        Hallar hämtar alltid sin matchlista (ett anrop). Full hämtning görs
        ändå om en aktiv match saknar tävlings-ID eller om förra fulla
        hämtningen är äldre än profilens intervall.
        """
        stale = time.monotonic() - self._last_full_fetch > self.profile.full_fetch
        active = [m for m in previous if is_active(m, now)]
        if (
            self.team_id is not None
            and active
            and not stale
            and all(m.competition_id for m in active)
        ):
            active_ids = active_competition_ids(previous, now)
            fresh = await self.client.get_competition_matches(active_ids, self.team_id)
            _LOGGER.debug("Snabbpolling: %d tävling(ar)", len(active_ids))
            return merge_by_id(previous, fresh)

        if self.object_type is ObjectType.VENUE:
            matches = await self.client.get_venue_matches(
                self.season_id, self.object_id
            )
        else:
            matches = await self.client.get_team_matches(self.season_id, self.object_id)
        self._last_full_fetch = time.monotonic()
        return matches

    async def _update_details(
        self, previous: tuple[Match, ...], matches: list[Match]
    ) -> None:
        """Matchdetaljer för pågående matcher, bara när något kan ha hänt.

        Hämtas om detaljer saknas, om ställning eller status ändrats, och
        annars var DETAIL_EVERY:e pollning. Avstängt om händelser är av.
        Fel behåller gamla detaljer.
        """
        live = [m for m in matches if m.is_live] if self.events_enabled else []
        live_ids = {m.match_id for m in live}
        self._details = {k: v for k, v in self._details.items() if k in live_ids}
        self._polls_since_detail = {
            k: v for k, v in self._polls_since_detail.items() if k in live_ids
        }
        before = {m.match_id: m for m in previous}
        due = [
            m
            for m in live
            if detail_due(
                m,
                before.get(m.match_id),
                m.match_id in self._details,
                self._polls_since_detail.get(m.match_id, 0),
            )
        ]
        due_ids = {m.match_id for m in due}
        for m in live:
            if m.match_id not in due_ids:
                self._polls_since_detail[m.match_id] = (
                    self._polls_since_detail.get(m.match_id, 0) + 1
                )
        results = await asyncio.gather(
            *(self.client.get_match_detail(m.match_id) for m in due),
            return_exceptions=True,
        )
        raise_if_cancelled(results)
        for match, result in zip(due, results, strict=True):
            if isinstance(result, BaseException):
                _LOGGER.debug("Matchdetaljer saknas: %s", type(result).__name__)
            else:
                self._details[match.match_id] = result
                self._polls_since_detail[match.match_id] = 0

    def _slow_due(self, previous: tuple[Match, ...], matches: list[Match]) -> bool:
        if self.team_id is None:
            return False
        if self._slow_fetched_at is None:
            return True
        elapsed = time.monotonic() - self._slow_fetched_at
        if elapsed > SLOW_REFRESH_INTERVAL:
            return True
        if self._slow_failed and elapsed > SLOW_RETRY_INTERVAL:
            return True  # förra hämtningen misslyckades: försök igen
        return newly_finished(previous, matches)

    async def _update_slow_data(self, refresh_team: bool = False) -> None:
        """Trupp, tabell och spelarstatistik. Fel behåller gammal data."""
        team_id = self.team_id
        if team_id is None:
            return
        info = await self._safe(
            self.client.team_info(self.season_id, team_id, refresh=refresh_team)
        )
        if info is None:
            self._slow_failed = True
            return
        self._slow_failed = False
        self._team_info = info
        competitions = info.competitions
        now = time.monotonic()
        due = standings_due(
            competitions, self._empty_standings, now, EMPTY_STANDINGS_RECHECK
        )
        skipped = len(competitions) - len(due)
        tables = await asyncio.gather(
            *(self.client.get_standings(cid, competitions[cid]) for cid in due),
            return_exceptions=True,
        )
        raise_if_cancelled(tables)
        for table in tables:
            if isinstance(table, BaseException):
                self._slow_failed = True
                _LOGGER.debug("Tabell saknas: %s", type(table).__name__)
            elif table.rows:
                self._standings[table.competition_id] = table
                self._empty_standings.pop(table.competition_id, None)
            else:
                # En tom tabell är ett giltigt svar: många ungdomsserier
                # publicerar ingen tabell. Kontrolleras igen om en vecka.
                self._empty_standings[table.competition_id] = now
        if skipped:
            _LOGGER.debug("%d tabeller utan rader hoppas över", skipped)
        if self.player_ids:
            stats = await self._safe(
                self.client.get_player_stats(list(competitions), set(self.player_ids))
            )
            if stats is None:
                self._slow_failed = True
            else:
                self._player_stats = stats
        self._slow_fetched_at = time.monotonic()
        _LOGGER.debug(
            "Långsam data: %d tabeller, %d av %d spelare",
            len(self._standings),
            len(self._player_stats),
            len(self.player_ids),
        )

    def _schedule_retry(self, err: IbisError) -> None:
        """Nästa försök: snart vid tillfälliga fel, senare vid permanenta."""
        current = self.update_interval.total_seconds() if self.update_interval else 0
        seconds = retry_interval(err, current or self.profile.far)
        self.update_interval = timedelta(seconds=seconds)
        _LOGGER.debug(
            "%s fel (%s), nytt försök om %ds",
            "Tillfälligt" if err.transient else "Permanent",
            type(err).__name__,
            seconds,
        )

    async def _safe(self, call: Awaitable[_T]) -> _T | None:
        try:
            return await call
        except IbisError as err:
            _LOGGER.debug("Hämtning misslyckades: %s", type(err).__name__)
            return None

    async def _update_lineups(self, matches: list[Match], now: datetime) -> None:
        """Kontrollera laguppställningen inom tre dygn före lagets matcher.

        En påminnelse (lineup_missing) skickas en gång per match om inga
        spelare är inlagda. När spelare finns hämtas den inte igen förrän
        matchen startat; då hämtas den en sista gång för att visa den
        uppställning som gäller. Fel loggas och ignoreras; nästa försök görs
        vid nästa kontroll.
        """
        self._lineup_events = []
        due = lineup_matches(matches, self.team_id, now)
        started = started_lineup_matches(matches, self.team_id)
        keep = {m.match_id for m in (*due, *started)}
        self._lineup_final &= keep
        self._lineups = {k: v for k, v in self._lineups.items() if k in keep}
        self._lineup_checked = {
            k: v for k, v in self._lineup_checked.items() if k in keep
        }
        self._lineup_warned &= keep
        if self.team_id is None:
            return
        for match in due:
            if self._lineups.get(match.match_id, 0) > 0:
                continue
            checked = self._lineup_checked.get(match.match_id)
            if checked is not None and time.monotonic() - checked < LINEUP_RECHECK:
                continue
            try:
                counts = await self.client.get_lineup_counts(match.match_id)
            except IbisError as err:
                _LOGGER.debug("Laguppställning kunde inte hämtas: %s", err)
                continue
            self._lineup_checked[match.match_id] = time.monotonic()
            players = own_lineup_count(match, self.team_id, counts)
            self._lineups[match.match_id] = players
            _LOGGER.debug("Laguppställning %s: %d spelare", match.match_id, players)
            # Inte vid första uppdateringen: då kommer påminnelsen vid nästa.
            if (
                players == 0
                and self.data is not None
                and match.match_id not in self._lineup_warned
            ):
                self._lineup_warned.add(match.match_id)
                self._lineup_events.append(lineup_event(match, self.object_name))
        for match in started:
            if match.match_id in self._lineup_final:
                continue
            try:
                counts = await self.client.get_lineup_counts(match.match_id)
            except IbisError as err:
                _LOGGER.debug("Laguppställning kunde inte hämtas: %s", err)
                continue
            self._lineup_final.add(match.match_id)
            players = own_lineup_count(match, self.team_id, counts)
            self._lineups[match.match_id] = players
            _LOGGER.debug(
                "Laguppställning vid start %s: %d spelare", match.match_id, players
            )

    async def async_refresh_now(self, include_standings: bool = False) -> None:
        """Uppdatera direkt (tjänsten innebandy.refresh).

        include_standings tvingar även fram tabell och spelarstatistik.
        """
        if include_standings:
            self._slow_fetched_at = None
            self._empty_standings.clear()
        await self.async_refresh()

    # ------------------------------------------------------------ events

    @callback
    def _fire_events(self, previous: tuple[Match, ...], matches: list[Match]) -> None:
        """Skicka nya händelser på eventbussen (inte vid första uppdateringen).

        Varje event får postens ID och namn, så att en automation kan lyssna
        på alla lag och hallar och ändå se vilken det gäller. Händelserna
        sparas också i new_events/new_changes för händelseentiteten.
        """
        self.new_events = ()
        self.new_changes = ()
        first_update = self.data is None
        by_id = {m.match_id: m for m in matches}
        events: list[IbisEvent] = []
        for match_id, detail in self._details.items():
            match = by_id[match_id]
            new_goals = [
                g for g in detail.goals if g.event_id not in self._seen_event_ids
            ]
            new_penalties = [
                p for p in detail.penalties if p.event_id not in self._seen_event_ids
            ]
            self._seen_event_ids.update(g.event_id for g in new_goals)
            self._seen_event_ids.update(p.event_id for p in new_penalties)
            events += goal_events(match, new_goals) + penalty_events(
                match, new_penalties
            )
        # Behåll bara ID:n för matcher som fortfarande pågår, så att mängden
        # inte växer över säsongen.
        live_ids = {g.event_id for d in self._details.values() for g in d.goals}
        live_ids |= {p.event_id for d in self._details.values() for p in d.penalties}
        self._seen_event_ids &= live_ids
        if first_update:
            return

        status = status_events(previous, matches, self._known_periods())
        for event in status:
            if event.type is EventType.MATCH_ENDED:
                self._periods.pop(event.match_id, None)
            elif event.period is not None:
                self._periods[event.match_id] = event.period
        # Påminnelser om laguppställning får matchlänken som övriga händelser.
        events = status + events + self._lineup_events
        changes = schedule_changes(previous, matches)
        # Länk till matchsidan, t.ex. för en knapp i notisen.
        all_by_id = by_id | {m.match_id: m for m in previous}
        urls = {
            match_id: match_url(self.season_id, m.competition_id, match_id)
            for match_id, m in all_by_id.items()
        }
        events = [replace(e, url=urls.get(e.match_id)) for e in events]
        changes = [replace(c, url=urls.get(c.match_id)) for c in changes]
        # Innebandy Play har egen länk (sändningen eller höjdpunkten).
        events += self._play_events
        self.new_events = tuple(events)
        self.new_changes = tuple(changes)
        # Eventbussen: samma händelse bara en gång, även om flera poster
        # (t.ex. ett lag och hallen) bevakar matchen. Händelseentiteten per
        # post påverkas inte.
        source = self.event_source
        is_venue = self.team_id is None
        fired = 0
        for event in events:
            if is_venue and self._dedupe.team_tracks(event.match_id):
                continue  # laget skickar den, med lagets namn
            if self._dedupe.first_time(event_key(event)):
                self.hass.bus.async_fire(
                    EVENT_MATCH_EVENT, event.as_event_data() | source
                )
                fired += 1
        for change in changes:
            if is_venue and self._dedupe.team_tracks(change.match_id):
                continue
            if self._dedupe.first_time(change_key(change)):
                self.hass.bus.async_fire(
                    EVENT_MATCH_CHANGED, change.as_event_data() | source
                )
                fired += 1
        if events or changes:
            _LOGGER.debug(
                "%d match-event, %d ändringar, %d skickade (övriga redan skickade)",
                len(events),
                len(changes),
                fired,
            )

    @property
    def event_source(self) -> dict[str, str | int | None]:
        """Vilken post ett event kommer från."""
        return {
            "entry_id": self.config_entry.entry_id,
            "name": self.object_name,
            "object_type": str(self.object_type),
        }

    @callback
    def _create_not_found_issue(self) -> None:
        """Repairs-issue när hallen/laget inte hittas (kräver användaråtgärd)."""
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self._not_found_issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="object_not_found",
            translation_placeholders={"name": self.object_name},
        )
