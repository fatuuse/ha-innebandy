"""Ren parsing av API:ets JSON till Match. Inga aiohttp/HA-importer.

Separerad från api.py så att den kan testas utan nätverksbibliotek.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from functools import cache
from typing import Any
from zoneinfo import ZoneInfo

from .const import CURRENT_SEASON_ID, PLAY_BASE, MatchStatus
from .models import (
    CareerRow,
    GoalEvent,
    Match,
    MatchDetail,
    PenaltyEvent,
    PlayerLicense,
    PlayerProfile,
    PlayerStats,
    PlayGame,
    SquadPlayer,
    Standings,
    StandingsRow,
    TeamInfo,
    TeamLeader,
)

_LOGGER = logging.getLogger(__name__)


# API:et skickar MatchDateTime utan tidszon ("2026-09-26T13:00:00") –
# tiden är svensk lokal tid. Normaliseras alltid till UTC så att
# jämförelser mot datetime.utcnow()/dt_util.utcnow() aldrig kraschar
# på naive-vs-aware (TypeError).
@cache
def api_timezone() -> ZoneInfo:
    """Tidszonen API:et anger tider i. Läses från disk första gången den
    behövs och cachas sedan. Modulen ska vara fri från homeassistant-
    importer, därför inte dt_util.get_time_zone()."""
    return ZoneInfo("Europe/Stockholm")


def parse_match(raw: dict[str, Any]) -> Match:
    """Parsa ett rått match-objekt från api.innebandy.se."""
    dt = _parse_datetime(raw.get("MatchDateTime", ""))

    try:
        status = MatchStatus(raw.get("MatchStatus", 0))
    except ValueError:
        status = MatchStatus.UNKNOWN

    referees = tuple(
        str(name) for name in (raw.get("Referee1"), raw.get("Referee2")) if name
    )
    periods = sorted(
        (r for r in raw.get("IntermediateResults") or [] if isinstance(r, dict)),
        key=lambda r: _int(r.get("Period")),
    )

    return Match(
        match_id=raw.get("MatchID", 0),
        status=status,
        dt=dt,
        home_team=str(raw.get("HomeTeam") or "").strip(),
        away_team=str(raw.get("AwayTeam") or "").strip(),
        home_score=_score(raw.get("GoalsHomeTeam")),
        away_score=_score(raw.get("GoalsAwayTeam")),
        has_final=bool(raw.get("HasFinalResult")),
        cancelled=bool(raw.get("Cancelled")),
        postponed=bool(raw.get("Postponed")),
        time_missing=bool(raw.get("MatchTimeMissing")),
        venue=(raw.get("Venue") or "").strip(),
        competition=str(raw.get("CompetitionName") or "").strip(),
        season_id=raw.get("SeasonID", CURRENT_SEASON_ID),
        broadcast_url=raw.get("BroadcastUrl") or None,
        competition_id=raw.get("CompetitionID"),
        home_team_id=_optional_id(raw.get("HomeTeamID")),
        away_team_id=_optional_id(raw.get("AwayTeamID")),
        home_logo=raw.get("HomeTeamLogotypeUrl") or None,
        away_logo=raw.get("AwayTeamLogotypeUrl") or None,
        ticket_url=raw.get("TicketUrl") or None,
        referees=referees,
        spectators=_optional_id(raw.get("Spectators")),
        venue_latitude=_optional_float(raw.get("VenueLatitude")),
        venue_longitude=_optional_float(raw.get("VenueLongitude")),
        venue_id=_optional_id(raw.get("VenueID")),
        home_team_short=str(raw.get("HomeTeamShortName") or "").strip(),
        away_team_short=str(raw.get("AwayTeamShortName") or "").strip(),
        age_category=str(raw.get("AgeCategoryName") or "").strip(),
        category=str(raw.get("CategoryName") or "").strip(),
        home_shirt_color=str(raw.get("HomeTeamShirtColor") or "").strip(),
        home_alt_shirt_color=str(raw.get("HomeTeamAltShirtColor") or "").strip(),
        away_shirt_color=str(raw.get("AwayTeamShirtColor") or "").strip(),
        away_alt_shirt_color=str(raw.get("AwayTeamAltShirtColor") or "").strip(),
        period_scores=tuple(
            (_int(r.get("GoalsHomeTeam")), _int(r.get("GoalsAwayTeam")))
            for r in periods
        ),
    )


def parse_matches(raw_list: Any) -> list[Match]:
    """Parsa en lista av matcher. Returnerar tom lista på oväntad form.

    Poster som inte går att tolka hoppas över och räknas; att alla poster
    faller bort loggas som varning (API:et har troligen ändrat form).
    """
    if not isinstance(raw_list, list):
        return []
    matches: list[Match] = []
    bad = 0
    for raw in raw_list:
        if not isinstance(raw, dict) or not _optional_id(raw.get("MatchID")):
            bad += 1
            continue
        try:
            matches.append(parse_match(raw))
        except (TypeError, ValueError, AttributeError) as err:
            bad += 1
            _LOGGER.debug("Match kunde inte tolkas: %s", type(err).__name__)
    if bad and not matches:
        _LOGGER.warning(
            "Inga av %d matcher kunde tolkas; API:ets svar kan ha ändrats", bad
        )
    elif bad:
        _LOGGER.debug("%d av %d matcher kunde inte tolkas", bad, len(raw_list))
    return matches


def _parse_datetime(dt_str: str) -> datetime | None:
    """Parsa MatchDateTime och normalisera till UTC (aware).

    API:et skickar '0001-01-01T00:00:00' när tid saknas och lokal svensk
    tid (utan suffix) i övriga fall.
    """
    if not dt_str or dt_str.startswith("0001"):
        return None
    try:
        dt = datetime.fromisoformat(dt_str)
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=api_timezone()).astimezone(UTC)
    return dt.astimezone(UTC)


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _score(value: Any) -> int | None:
    """Antal mål som int, eller None om det saknas eller är ogiltigt.

    API:et skickar int, men en sträng ("4") eller ett heltal som float
    accepteras så att jämförelser i summaries aldrig får fel typ.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        return int(value) if value.is_integer() and value >= 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _optional_id(value: Any) -> int | None:
    return value if isinstance(value, int) and value > 0 else None


def _optional_float(value: Any) -> float | None:
    if isinstance(value, int | float) and not isinstance(value, bool) and value:
        return float(value)
    return None


def _sorted_events(raw_match: dict[str, Any]) -> list[dict[str, Any]]:
    events = [e for e in raw_match.get("Events") or [] if isinstance(e, dict)]
    events.sort(
        key=lambda e: (
            _int(e.get("Period")),
            _int(e.get("Minute")),
            _int(e.get("Second")),
            _int(e.get("MatchEventID")),
        )
    )
    return events


def _side(event: dict[str, Any], raw_match: dict[str, Any]) -> bool | None:
    """Hemmalag (True), bortalag (False) eller okänt (None) för en händelse."""
    if isinstance(event.get("IsHomeTeam"), bool):
        return bool(event["IsHomeTeam"])
    team_id = _optional_id(event.get("MatchTeamID") or event.get("TeamID"))
    if team_id is not None:
        if team_id == _optional_id(raw_match.get("HomeTeamID")):
            return True
        if team_id == _optional_id(raw_match.get("AwayTeamID")):
            return False
    return None


def _goal(
    event: dict[str, Any], score: tuple[int, int], is_home: bool | None
) -> GoalEvent:
    return GoalEvent(
        event_id=_int(event.get("MatchEventID")),
        match_id=_int(event.get("MatchID")),
        period=_int(event.get("Period")),
        minute=_int(event.get("Minute")),
        second=_int(event.get("Second")),
        scorer_id=_optional_id(event.get("PlayerID")),
        scorer_name=str(event["PlayerName"]),
        assist_id=_optional_id(event.get("PlayerAssistID")),
        assist_name=event.get("PlayerAssistName") or None,
        team_name=str(event.get("MatchTeamName") or "").strip(),
        is_home_team=is_home,
        home_goals=score[0],
        away_goals=score[1],
    )


def _penalty(event: dict[str, Any], is_home: bool | None) -> PenaltyEvent:
    name = event.get("PlayerName") or event.get("PersonName") or ""
    return PenaltyEvent(
        event_id=_int(event.get("MatchEventID")),
        match_id=_int(event.get("MatchID")),
        period=_int(event.get("Period")),
        minute=_int(event.get("Minute")),
        second=_int(event.get("Second")),
        player_id=_optional_id(event.get("PlayerID")),
        player_name=str(name),
        penalty=str(event.get("PenaltyName") or event.get("PenaltyCode") or ""),
        team_name=str(event.get("MatchTeamName") or "").strip(),
        is_home_team=is_home,
    )


def parse_match_detail(raw_match: Any) -> MatchDetail:
    """Mål, utvisningar och skott ur ett match-objekt från matches/{id}.

    Mål: en händelse där ställningen ökar och en spelare är angiven.
    Utvisning: ifylld PenaltyCode.
    """
    if not isinstance(raw_match, dict):
        return MatchDetail()
    goals: list[GoalEvent] = []
    penalties: list[PenaltyEvent] = []
    previous = (0, 0)
    for event in _sorted_events(raw_match):
        score = (_int(event.get("GoalsHomeTeam")), _int(event.get("GoalsAwayTeam")))
        is_goal = sum(score) > sum(previous)
        side = _side(event, raw_match)
        # Vilket lag som gjorde målet syns säkrast på vilken siffra som ökade.
        if score[0] > previous[0] and score[1] == previous[1]:
            scorer_home: bool | None = True
        elif score[1] > previous[1] and score[0] == previous[0]:
            scorer_home = False
        else:
            scorer_home = side
        if sum(score) > sum(previous):
            previous = score
        if is_goal and event.get("PlayerName"):
            goals.append(_goal(event, score, scorer_home))
        elif event.get("PenaltyCode"):
            penalties.append(_penalty(event, side))

    shots = [s for s in raw_match.get("ShotsOnGoal") or [] if isinstance(s, dict)]
    return MatchDetail(
        goals=tuple(goals),
        penalties=tuple(penalties),
        shots_home=sum(_int(s.get("ShotsHomeTeam")) for s in shots) if shots else None,
        shots_away=sum(_int(s.get("ShotsAwayTeam")) for s in shots) if shots else None,
    )


def parse_goal_events(raw_match: Any) -> list[GoalEvent]:
    """Mål ur Match.Events, i tidsordning (reservlogik utan typ-ID:n)."""
    return list(parse_match_detail(raw_match).goals)


def parse_standings(raw: Any, competition_id: int, competition: str) -> Standings:
    """Tabell ur competitions/{id}/standings.

    Specen anger ett objekt med StandingsRows, men svaret kan också vara en
    lista – av rader eller av tabeller (t.ex. en per grupp). Alla former
    tolkas; rader från flera tabeller slås ihop.
    """
    rows: list[StandingsRow] = []
    for row in _standings_rows(raw):
        if not isinstance(row, dict) or not _optional_id(row.get("TeamID")):
            continue
        played = _int(row.get("PlayedMatchesHome")) + _int(row.get("PlayedMatchesAway"))
        goals_for = _int(row.get("GoalsScoredHome")) + _int(row.get("GoalsScoredAway"))
        goals_against = _int(row.get("GoalsAgainstHome")) + _int(
            row.get("GoalsAgainstAway")
        )
        rows.append(
            StandingsRow(
                team_id=_int(row.get("TeamID")),
                team_name=str(row.get("TeamName") or ""),
                position=_int(row.get("Position")),
                points=_int(row.get("Points")),
                played=played,
                wins=_int(row.get("WinsHome")) + _int(row.get("WinsAway")),
                draws=_int(row.get("DrawsHome")) + _int(row.get("DrawsAway")),
                losses=_int(row.get("LossesHome")) + _int(row.get("LossesAway")),
                goals_for=goals_for,
                goals_against=goals_against,
                goal_diff=goals_for - goals_against,
            )
        )
    rows.sort(key=lambda r: (r.position or 999, r.team_name))
    return Standings(competition_id, competition, tuple(rows))


def _standings_rows(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, dict):
        if "StandingsRows" in raw:
            return [r for r in raw.get("StandingsRows") or [] if isinstance(r, dict)]
        for key in ("Standings", "Groups", "Tables"):
            if isinstance(raw.get(key), list):
                return _standings_rows(raw[key])
        return []
    if isinstance(raw, list):
        rows: list[dict[str, Any]] = []
        for item in raw:
            if isinstance(item, dict) and "TeamID" in item:
                rows.append(item)
            else:
                rows.extend(_standings_rows(item))
        return rows
    return []


def parse_player_stats(raws: list[Any], player_ids: set[int]) -> dict[int, PlayerStats]:
    """Summera playerstatistics över flera tävlingar för valda spelare."""
    result: dict[int, PlayerStats] = {}
    for raw in raws:
        rows = raw.get("PlayerStatisticsRows") if isinstance(raw, dict) else None
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            player_id = _int(row.get("PlayerID"))
            if player_id not in player_ids:
                continue
            old = result.get(player_id)
            result[player_id] = PlayerStats(
                player_id=player_id,
                name=str(row.get("PlayerName") or (old.name if old else "")),
                team=str(row.get("TeamName") or (old.team if old else "")),
                matches=_int(row.get("MatchesPlayed")) + (old.matches if old else 0),
                goals=_int(row.get("GoalsScored")) + (old.goals if old else 0),
                assists=_int(row.get("Assists")) + (old.assists if old else 0),
                points=_int(row.get("Points")) + (old.points if old else 0),
                penalty_minutes=_int(row.get("PenaltyMinutes"))
                + (old.penalty_minutes if old else 0),
                image_url=row.get("ImageUrl") or (old.image_url if old else None),
            )
    return result


def parse_team_info(raw: Any) -> TeamInfo:
    """Tävlingar, trupp och ledare ur lagobjektet.

    Bara de fält som behövs för sensorerna tas med. Ålder, födelseår,
    bilder, person-ID, personnummer och kontaktuppgifter läses aldrig.
    """
    if not isinstance(raw, dict):
        return TeamInfo(competitions={})
    competitions = {
        comp_id: str(comp.get("Name") or comp.get("CompetitionName") or comp_id).strip()
        for comp in raw.get("Competitions") or []
        if isinstance(comp, dict)
        and (comp_id := _optional_id(comp.get("CompetitionID")))
    }
    players = [
        SquadPlayer(
            name=str(p.get("Name") or "").strip(),
            number=_optional_id(p.get("ShirtNo")),
            position=str(p.get("Position") or "").strip(),
            captain=bool(p.get("Captain")),
            matches=_int(p.get("Matches")),
            goals=_int(p.get("Goals")),
            assists=_int(p.get("Assists")),
            points=_int(p.get("Points")),
        )
        for p in raw.get("Players") or []
        if isinstance(p, dict) and p.get("Name")
    ]
    players.sort(key=lambda p: (p.number is None, p.number or 0, p.name))
    leaders = [
        TeamLeader(
            name=str(t.get("Name") or "").strip(),
            role=str(t.get("RoleName") or "").strip(),
        )
        for t in raw.get("TeamPersons") or []
        if isinstance(t, dict) and t.get("Name")
    ]
    return TeamInfo(competitions, tuple(players), tuple(leaders))


def parse_player(raw: Any) -> PlayerProfile | None:
    """Spelare med statistik och licenser, senaste säsongen först.

    Ålder, födelseår och person-ID läses aldrig.
    """
    if not isinstance(raw, dict) or not (
        player_id := _optional_id(raw.get("PlayerID"))
    ):
        return None
    licenses = [
        PlayerLicense(
            season_id=_int(lic.get("SeasonID")),
            season=str(lic.get("SeasonName") or "").strip(),
            club=str(lic.get("AssociationName") or "").strip(),
            club_logo=lic.get("AssociationLogotypeUrl") or None,
            license_type=str(lic.get("LicenseTypeName") or "").strip(),
        )
        for lic in raw.get("LicenseHistory") or []
        if isinstance(lic, dict)
    ]
    licenses.sort(key=lambda lic: lic.season_id, reverse=True)
    club = str(
        raw.get("LicensedAssociationName") or (licenses[0].club if licenses else "")
    ).strip()
    return PlayerProfile(
        player_id=player_id,
        name=str(raw.get("Name") or player_id).strip(),
        club=club,
        matches=_int(raw.get("Matches")),
        goals=_int(raw.get("Goals")),
        assists=_int(raw.get("Assists")),
        points=_int(raw.get("Points")),
        penalty_minutes=_int(raw.get("PenaltyMinutes")),
        number=_optional_id(raw.get("ShirtNo")),
        position=str(raw.get("Position") or "").strip(),
        captain=bool(raw.get("Captain")),
        image_url=raw.get("ImageUrl") or None,
        licenses=tuple(licenses),
    )


def _optional_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def parse_player_career(raw: Any) -> tuple[CareerRow, ...]:
    """Spelarens tävlingar per säsong, senaste säsongen först."""
    rows_raw = raw.get("PlayerCareerRows") if isinstance(raw, dict) else None
    rows = [
        CareerRow(
            season_id=_int(row.get("SeasonID")),
            season=str(row.get("Season") or "").strip(),
            competition_id=_int(row.get("CompetitionID")),
            competition=str(row.get("Competition") or "").strip(),
            team_id=_optional_id(row.get("TeamID")),
            team=str(row.get("Team") or "").strip(),
            matches=_int(row.get("Matches")),
            goals=_optional_int(row.get("Goals")),
            assists=_optional_int(row.get("Assists")),
            points=_optional_int(row.get("Points")),
            penalty_minutes=_optional_int(row.get("PenaltyMinutes")),
            current=bool(row.get("CurrentSeason")),
        )
        for row in rows_raw or []
        if isinstance(row, dict)
    ]
    rows.sort(key=lambda r: (-r.season_id, r.competition))
    return tuple(rows)


def parse_play_games(raw: Any) -> list[PlayGame]:
    """Matcher från Innebandy Plays samlingar (games, videos_and_replays).

    Länkarna följer play.innebandy.se: /{kanal}/games/g/{ident} för matchen
    och /{kanal}/watch/{slug} för höjdpunkter.
    """
    if not isinstance(raw, list):
        return []
    games: list[PlayGame] = []
    for item in raw:
        if not isinstance(item, dict) or item.get("type") != "game":
            continue
        ident = str(item.get("ident") or "").strip()
        company = item.get("display_company")
        channel = (
            str(company.get("subdomain") or "") if isinstance(company, dict) else ""
        )
        if not ident or not channel:
            continue
        start = item.get("start_at")
        highlight = str(item.get("highlight_slug") or "").strip()
        duration = item.get("duration")
        games.append(
            PlayGame(
                ident=ident,
                title=str(item.get("title") or "").strip(),
                start=(
                    datetime.fromtimestamp(start, UTC)
                    if isinstance(start, int | float) and start > 0
                    else None
                ),
                url=f"{PLAY_BASE}/{channel}/games/g/{ident}",
                is_live=bool(item.get("is_live_and_started")),
                has_livestream=bool(item.get("has_livestream")),
                is_replay=bool(item.get("is_replay")),
                highlight_url=(
                    f"{PLAY_BASE}/{channel}/watch/{highlight}" if highlight else None
                ),
                duration=duration if isinstance(duration, int) else None,
            )
        )
    return games


def parse_lineup_counts(raw: Any) -> tuple[int, int]:
    """Antal inlagda spelare (hemma, borta) ur matches/{id}/lineups.

    Listan är null tills laget lagt in spelare. Bara antalet används;
    namn och personuppgifter läses inte.
    """
    if not isinstance(raw, dict):
        return (0, 0)

    def count(key: str) -> int:
        players = raw.get(key)
        return len(players) if isinstance(players, list) else 0

    return (count("HomeTeamPlayers"), count("AwayTeamPlayers"))
