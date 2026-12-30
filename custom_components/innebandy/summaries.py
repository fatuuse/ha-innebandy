"""Ren affärslogik – ingen aiohttp/homeassistant-import, helt testbar.

Coordinatorn anropar build_ibis_data() en gång per uppdatering. Entities
gör ingen egen filtrering/sortering/tidsjämförelse, de läser bara
resultatet (IbisData).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, Final

from .const import (
    DETAIL_EVERY,
    LINEUP_WARNING,
    MAX_MATCH_LENGTH,
    NEAR_WINDOW,
    POLL_INTERVAL_FAR,
    POLL_INTERVAL_MIN,
    POLL_INTERVAL_NEAR,
    PRE_MATCH_WINDOW,
    STATS_BASE,
    ChangeType,
    EventType,
    MatchStatus,
    ObjectType,
    Outcome,
)
from .models import (
    AttrRow,
    AttrValue,
    CalendarEntry,
    CareerRow,
    GoalEvent,
    IbisData,
    IbisEvent,
    Match,
    MatchChange,
    MatchDetail,
    PenaltyEvent,
    PlayerData,
    PlayerProfile,
    PlayerStats,
    PlayGame,
    Standings,
    StandingsRow,
    TeamInfo,
)

MATCH_DURATION: Final = timedelta(hours=1)
# Ställning under pågående match innan något mål registrerats.
NO_GOALS_SCORE: Final = "0 – 0"


# ------------------------------------------------------------ urval


def find_live_match(matches: Iterable[Match]) -> Match | None:
    """Första matchen som pågår (spel eller periodpaus), om någon."""
    return next((m for m in matches if m.is_live), None)


def find_upcoming(matches: Iterable[Match], now: datetime) -> list[Match]:
    """Kommande matcher (ej avslutade/inställda/flyttade), tidssorterade."""
    dated = [
        (m.dt, m) for m in matches if m.is_upcoming and m.dt is not None and m.dt > now
    ]
    dated.sort(key=lambda pair: pair[0])
    return [m for _, m in dated]


def find_last_finished(matches: Iterable[Match]) -> Match | None:
    """Senast spelade avslutade matchen."""
    dated = [(m.dt, m) for m in matches if m.is_finished and m.dt is not None]
    return max(dated, key=lambda pair: pair[0])[1] if dated else None


def outcome(match: Match | None, team_id: int | None) -> Outcome | None:
    """Vinst/oavgjort/förlust för det bevakade laget. None för hallar."""
    if (
        match is None
        or team_id is None
        or match.home_score is None
        or match.away_score is None
    ):
        return None
    if team_id == match.home_team_id:
        own, other = match.home_score, match.away_score
    elif team_id == match.away_team_id:
        own, other = match.away_score, match.home_score
    else:
        return None
    if own > other:
        return Outcome.WIN
    if own < other:
        return Outcome.LOSS
    return Outcome.DRAW


def is_active(match: Match, now: datetime) -> bool:
    """Pågår, eller är nära avspark/kan ha startat utan att status ändrats."""
    if match.is_live:
        return True
    if match.dt is None or match.is_finished or match.cancelled or match.postponed:
        return False
    start = match.dt - timedelta(seconds=PRE_MATCH_WINDOW)
    end = match.dt + timedelta(seconds=MAX_MATCH_LENGTH)
    return start <= now <= end


def next_update_seconds(
    matches: Iterable[Match],
    now: datetime,
    live_interval: int,
    near: int = POLL_INTERVAL_NEAR,
    far: int = POLL_INTERVAL_FAR,
    live_polling: bool = True,
) -> int:
    """Sekunder till nästa uppdatering.

    Utan snabbpolling (hallar): alltid far, oavsett matcher.

    Under aktiv match: live-intervallet. Annars vakna när förfönstret före
    nästa match börjar, men uppdatera minst var near:e sekund om matchen är
    inom ett dygn och var far:e sekund annars (för att upptäcka ändringar).
    """
    if not live_polling:
        return far
    matches = list(matches)
    if any(is_active(m, now) for m in matches):
        return live_interval
    pre = timedelta(seconds=PRE_MATCH_WINDOW)
    starts = [
        m.dt - pre
        for m in matches
        if m.is_upcoming and m.dt is not None and m.dt - pre > now
    ]
    if not starts:
        return far
    until = (min(starts) - now).total_seconds()
    cap = near if until <= NEAR_WINDOW else far
    return int(max(POLL_INTERVAL_MIN, min(until, cap)))


def detail_due(
    match: Match, previous: Match | None, has_detail: bool, polls_since: int
) -> bool:
    """Hämta matchdetaljer? Ja om de saknas, om ställning eller status
    ändrats, och annars var DETAIL_EVERY:e pollning (för utvisningar)."""
    if not has_detail or previous is None:
        return True
    if previous.score_str != match.score_str or previous.status != match.status:
        return True
    return polls_since + 1 >= DETAIL_EVERY


def active_competition_ids(matches: Iterable[Match], now: datetime) -> set[int]:
    """Tävlingar med en aktiv match (för snabb polling)."""
    return {m.competition_id for m in matches if m.competition_id and is_active(m, now)}


def merge_by_id(old: Iterable[Match], fresh: Iterable[Match]) -> list[Match]:
    """Ersätt matcher med samma ID, behåll övriga."""
    merged = {m.match_id: m for m in old}
    merged.update({m.match_id: m for m in fresh})
    return list(merged.values())


def matches_in_range(
    matches: tuple[Match, ...], start: datetime, end: datetime
) -> list[Match]:
    """Matcher vars tidsintervall [dt, dt+2h] överlappar [start, end].

    Inställda matcher och matcher utan känd tid utelämnas.
    """
    result: list[Match] = []
    for match in matches:
        if match.dt is None or match.cancelled:
            continue
        match_end = match.dt + MATCH_DURATION
        if match.dt > end or match_end < start:
            continue
        result.append(match)
    return result


_CLASS_RE: Final = re.compile(
    r"\b(?:Pojkar|Flickor|Pojk|Flick|Herrar|Damer|Mixed|Mix|P|F)\s*\d{2,4}",
    re.IGNORECASE,
)


def class_label(match: Match) -> str:
    """Hela klassnamnet, t.ex. "Pantamera Flickor 2010/2011 C".

    Åldersklassen används om API:et anger den, annars tävlingsnamnet.
    Tom sträng om namnet inte innehåller någon årskull (t.ex. seniorserier).
    """
    for text in (match.age_category, match.category, match.competition):
        if _CLASS_RE.search(text or ""):
            return (text or "").strip()
    return ""


_CODE_RE: Final = re.compile(
    r"\b(Pojkar|Pojk|P|Flickor|Flick|F)\s*(\d{2,4}(?:/\d{2,4})?)\b",
    re.IGNORECASE,
)


def class_code(match: Match) -> str:
    """Kort årskull, t.ex. "P2013" ur "Pantamera Pojkar 2013 A".

    Tom sträng om klassen saknar årskull (t.ex. seniorserier).
    """
    for text in (match.age_category, match.category, match.competition):
        if found := _CODE_RE.search(text or ""):
            gender = "P" if found.group(1)[0].lower() == "p" else "F"
            return f"{gender}{found.group(2)}"
    return ""


def _with_code(name: str, code: str) -> str:
    if not name or code.lower() in name.replace(" ", "").lower():
        return name
    return f"{name} {code}"


def with_class_codes(match: Match) -> Match:
    """Matchen med årskull i lagnamnen ("Testlag A" blir "Testlag A P2013").

    Används för hallar, där flera årskullar från samma förening spelar.
    """
    if not (code := class_code(match)):
        return match
    home = _with_code(match.home_team, code)
    away = _with_code(match.away_team, code)
    if home == match.home_team and away == match.away_team:
        return match
    return replace(match, home_team=home, away_team=away)


def team_label(name: str, short: str) -> str:
    """Lagnamn med den extra information kortnamnet ger (t.ex. årskull).

    Kortnamnet används direkt om det innehåller hela namnet, läggs till
    inom parentes om det säger något annat, och ignoreras om det bara är en
    del av namnet.
    """
    if not short or short.lower() == name.lower():
        return name
    if not name or name.lower() in short.lower():
        return short
    if short.lower() in name.lower():
        return name
    return f"{name} ({short})"


def result_line(match: Match | None) -> str | None:
    """Resultat med lagnamn, t.ex. "Testlag A 4 – 2 Testlag B".

    Många ungdomsserier publicerar inget resultat; då visas matchen
    ("Testlag A – Testlag B") i stället för okänt, och attributet
    result_published är false.
    """
    if match is None:
        return None
    if match.home_score is None or match.away_score is None:
        return match.title
    return (
        f"{match.home_team} {match.home_score} – {match.away_score} {match.away_team}"
    )


def calendar_title(
    match: Match, team_id: int | None = None, team_name: str | None = None
) -> str:
    """Hemmalag – bortalag, med årskull/lagbeteckning när den finns.

    Det bevakade laget visas med namnet från sökträffen (team_name), som
    är det namn användaren valde.
    """

    def label(side_id: int | None, name: str, short: str) -> str:
        if team_name and team_id is not None and side_id == team_id:
            return team_name
        return team_label(name, short)

    home = label(match.home_team_id, match.home_team, match.home_team_short)
    away = label(match.away_team_id, match.away_team, match.away_team_short)
    return f"{home} – {away}"


def calendar_entry(
    match: Match | None, team_id: int | None = None, team_name: str | None = None
) -> CalendarEntry | None:
    """Kalenderhändelse för en match. None om tid saknas."""
    if match is None or match.dt is None:
        return None
    summary = calendar_title(match, team_id, team_name)
    code = class_code(match)
    if (cls := class_label(match)) and not (code and code in summary):
        summary = f"{cls} · {summary}"
    if match.is_live:
        summary = f"🔴 {summary}"
    if match.score_str:
        summary = f"{summary} ({match.score_str})"
    parts = [match.competition] if match.competition else []
    class_name = match.age_category or match.category
    if class_name and class_name.lower() not in match.competition.lower():
        parts.append(class_name)
    description = " · ".join(parts)
    if url := match_url(match.season_id, match.competition_id, match.match_id):
        description = f"{description}\n{url}" if description else url
    return CalendarEntry(
        start=match.dt,
        end=match.dt + MATCH_DURATION,
        summary=summary,
        description=description,
        location=match.venue,
    )


def entries_in_range(
    entries: tuple[CalendarEntry, ...], start: datetime, end: datetime
) -> list[CalendarEntry]:
    """Kalenderhändelser som överlappar [start, end]."""
    return [e for e in entries if e.start <= end and e.end >= start]


def pick_current_season(raw: Any) -> int | None:
    """Välj aktuell säsong ur /public/seasons.

    Enligt specen har Season fältet IsCurrentSeason. Saknas en markerad
    säsong används högsta SeasonID. None om inget kan tolkas.
    """
    if not isinstance(raw, list):
        return None
    seasons = [
        r for r in raw if isinstance(r, dict) and isinstance(r.get("SeasonID"), int)
    ]
    for season in seasons:
        if season.get("IsCurrentSeason"):
            return int(season["SeasonID"])
    return max((int(r["SeasonID"]) for r in seasons), default=None)


def parse_player_entries(text: str) -> tuple[list[int], list[str]]:
    """Spelare från fältet i lagets alternativ: ID:n, länkar och namn.

    Poster skiljs med komma, semikolon eller radbrytning. En post med bara
    siffror kan innehålla flera ID:n med mellanslag ("1 2 3", som tidigare).
    Allt annat som inte är en länk till spelarsidan tolkas som ett namn.
    """
    ids: set[int] = set()
    names: list[str] = []
    for part in re.split(r"[,;\n]", text):
        part = part.strip()
        if not part:
            continue
        tokens = part.split()
        if all(t.isdigit() for t in tokens):
            ids.update(int(t) for t in tokens if int(t) > 0)
        elif (player_id := parse_player_ref(part)) is not None:
            ids.add(player_id)
        elif part not in names:
            names.append(part)
    return sorted(ids), names


def pick_team_player(
    results: Sequence[Mapping[str, Any]], team_name: str
) -> tuple[int | None, int]:
    """Välj spelare ur namnsökningen för ett lag.

    Träffar vars förening ingår i lagets namn föredras. Returnerar
    (spelar-ID, antal kandidater); ID är None om det inte är entydigt.
    """
    team = team_name.lower()
    same_club = [
        r
        for r in results
        if (club := str(r.get("SecondaryObjectName") or "").strip().lower())
        and club in team
    ]
    candidates = same_club or list(results)
    if len(candidates) != 1:
        return None, len(candidates)
    player_id = candidates[0].get("ObjectID")
    if isinstance(player_id, int) and player_id > 0:
        return player_id, 1
    return None, 0


def filter_search_results(
    results: list[dict[str, Any]], query: str
) -> list[dict[str, Any]]:
    """Behåll träffar där alla ord i söktexten finns i namnet eller det
    relaterade objektet (t.ex. förening). Ger filtret inget används API:ets
    träffar som de är – API:et har redan sökt."""
    words = [w for w in query.lower().split() if w]

    def text(result: dict[str, Any]) -> str:
        return " ".join(
            str(result.get(key) or "") for key in ("Name", "SecondaryObjectName")
        ).lower()

    matching = [r for r in results if all(w in text(r) for w in words)]
    return matching or results


def search_label(result: Mapping[str, Any], match_count: int | None) -> str:
    """Etikett för en sökträff i config flow.

    Flera hallar kan heta likadant, så etiketten visar även relaterat
    objekt (t.ex. ort eller förening), antal matcher i säsongen och ID.
    För spelare visas senast aktiva säsong; ålder och födelseår visas inte.
    """
    name = str(result.get("Name") or result.get("ObjectID"))
    parts = [name]
    secondary = result.get("SecondaryObjectName")
    if isinstance(secondary, str) and secondary.strip() and secondary != name:
        parts.append(f"– {secondary.strip()}")
    if match_count is not None:
        parts.append(f"({match_count})")
    extended = result.get("ExtendedObjectInformation")
    season = (
        extended.get("LastActiveSeasonName") if isinstance(extended, dict) else None
    )
    if isinstance(season, str) and season.strip():
        parts.append(f"({season.strip()})")
    parts.append(f"#{result.get('ObjectID')}")
    return " ".join(parts)


# ----------------------------------------------------------- attribut


def own_logo(match: Match | None, team_id: int | None) -> str | None:
    """Det bevakade lagets logga i matchen (None för hallar)."""
    if match is None or team_id is None:
        return None
    if team_id == match.home_team_id:
        return match.home_logo
    if team_id == match.away_team_id:
        return match.away_logo
    return None


def opponent_logo(match: Match | None, team_id: int | None) -> str | None:
    """Motståndarens logga (None för hallar)."""
    if match is None or team_id is None:
        return None
    if team_id == match.home_team_id:
        return match.away_logo
    if team_id == match.away_team_id:
        return match.home_logo
    return None


def picture(match: Match | None, team_id: int | None) -> str | None:
    """Bild för en matchsensor: motståndarens logga för lag, hemmalagets
    för hallar (där det inte finns något eget lag)."""
    if match is None:
        return None
    if team_id is None:
        return match.home_logo
    return opponent_logo(match, team_id)


def team_logo(matches: Iterable[Match], team_id: int | None) -> str | None:
    """Lagets egen logga, från första match där den finns."""
    return next((logo for m in matches if (logo := own_logo(m, team_id))), None)


def match_attributes(
    match: Match | None,
    detail: MatchDetail | None = None,
    team_id: int | None = None,
    play: PlayGame | None = None,
    lineup: int | None = None,
) -> dict[str, AttrValue]:
    """Attribut för en match-sensor.

    Sensorns bild är motståndarens logga; den egna finns i own_logo.
    """
    if match is None:
        return {}
    attrs: dict[str, AttrValue] = {
        "match": match.title,
        "home_team": match.home_team,
        "away_team": match.away_team,
        "competition": match.competition,
        "venue": match.venue,
    }
    optional: dict[str, AttrValue] = {
        "url": match_url(match.season_id, match.competition_id, match.match_id),
        "own_logo": own_logo(match, team_id),
        "opponent_logo": opponent_logo(match, team_id),
        "home_logo": match.home_logo,
        "away_logo": match.away_logo,
        "team_class": class_label(match) or None,
        "start_time": match.dt.isoformat() if match.dt else None,
        "score": match.score_str,
        "period_scores": [f"{h} – {a}" for h, a in match.period_scores] or None,
        "latitude": match.venue_latitude,
        "longitude": match.venue_longitude,
        "broadcast_url": match.broadcast_url,
        "ticket_url": match.ticket_url,
        "play_url": play.url if play else None,
        "livestream": play.has_livestream if play else None,
        "highlight_url": play.highlight_url if play else None,
        "referees": list(match.referees) or None,
        "spectators": match.spectators,
        # Bara när laguppställningen kontrollerats (tre dygn före och vid start).
        "lineup_players": lineup,
        "lineup_registered": lineup > 0 if lineup is not None else None,
    }
    if detail is not None:
        optional["shots_home"] = detail.shots_home
        optional["shots_away"] = detail.shots_away
        teams = [
            event_team(match, p.team_name, p.is_home_team) for p in detail.penalties
        ]
        optional["penalties_home"] = teams.count(match.home_team)
        optional["penalties_away"] = teams.count(match.away_team)
        if detail.goals:
            last = detail.goals[-1]
            team = event_team(match, last.team_name, last.is_home_team)
            optional["last_goal"] = (
                f"{last.scorer_name} ({team})" if team else last.scorer_name
            )
    attrs.update({k: v for k, v in optional.items() if v is not None})
    return attrs


def shirt_attributes(match: Match) -> dict[str, AttrValue]:
    """Tröjfärger för båda lagen, hemma och borta, ord och alternativ."""
    colors: dict[str, AttrValue] = {
        "home_team_shirt_color": match.home_shirt_color,
        "home_team_alt_shirt_color": match.home_alt_shirt_color,
        "away_team_shirt_color": match.away_shirt_color,
        "away_team_alt_shirt_color": match.away_alt_shirt_color,
    }
    return {k: v for k, v in colors.items() if v}


def calendar_attributes(
    live: Match | None, nxt: Match | None, upcoming_count: int
) -> dict[str, AttrValue]:
    """Attribut för kalenderentiteten."""
    return {
        "live_match": live.title if live else None,
        "live_score": live.score_str if live else None,
        "next_match": nxt.title if nxt else None,
        "next_match_time": nxt.dt.isoformat() if nxt and nxt.dt else None,
        "next_venue": nxt.venue if nxt else None,
        "next_competition": nxt.competition if nxt else None,
        "next_url": (
            match_url(nxt.season_id, nxt.competition_id, nxt.match_id) if nxt else None
        ),
        "live_url": (
            match_url(live.season_id, live.competition_id, live.match_id)
            if live
            else None
        ),
        "upcoming_count": upcoming_count,
    }


def own_standings_row(standings: Standings, team_id: int) -> StandingsRow | None:
    return next((r for r in standings.rows if r.team_id == team_id), None)


def standings_attributes(
    standings: Standings, own: StandingsRow | None
) -> dict[str, AttrValue]:
    """Lagets rad plus hela tabellen ("table" sparas inte i recordern)."""
    attrs: dict[str, AttrValue] = {"competition": standings.competition}
    if own is not None:
        attrs.update(
            {
                "points": own.points,
                "played": own.played,
                "wins": own.wins,
                "draws": own.draws,
                "losses": own.losses,
                "goals_for": own.goals_for,
                "goals_against": own.goals_against,
                "goal_diff": own.goal_diff,
                "teams": len(standings.rows),
            }
        )
    table: list[AttrRow] = [
        {
            "position": r.position,
            "team": r.team_name,
            "played": r.played,
            "points": r.points,
            "goal_diff": r.goal_diff,
        }
        for r in standings.rows
    ]
    attrs["table"] = table
    return attrs


def squad_attributes(info: TeamInfo) -> dict[str, AttrValue]:
    """Truppen och ledarna som attribut (sparas inte i historiken)."""
    players: list[AttrRow] = [
        {
            "name": p.name,
            "number": p.number,
            "position": p.position or None,
            "captain": p.captain,
            "matches": p.matches,
            "goals": p.goals,
            "assists": p.assists,
            "points": p.points,
        }
        for p in info.players
    ]
    leaders: list[AttrRow] = [
        {"name": leader.name, "role": leader.role or None} for leader in info.leaders
    ]
    return {"players": players, "leaders": leaders}


def player_attributes(stats: PlayerStats) -> dict[str, AttrValue]:
    return {
        "player": stats.name,
        "team": stats.team,
        "matches": stats.matches,
        "goals": stats.goals,
        "assists": stats.assists,
        "penalty_minutes": stats.penalty_minutes,
    }


def build_ibis_data(
    matches: list[Match],
    now: datetime,
    *,
    team_id: int | None = None,
    team_name: str | None = None,
    details: Mapping[int, MatchDetail] | None = None,
    standings: Mapping[int, Standings] | None = None,
    players: Mapping[int, PlayerStats] | None = None,
    team_info: TeamInfo | None = None,
    play_links: Mapping[int, PlayGame] | None = None,
    play_replays: Sequence[PlayGame] = (),
    lineups: Mapping[int, int] | None = None,
) -> IbisData:
    """Beräkna allt entities visar – en gång per uppdatering."""
    links = play_links or {}
    details = details or {}
    standings = dict(standings or {})
    players = dict(players or {})
    upcoming = find_upcoming(matches, now)
    live = find_live_match(matches)
    nxt = upcoming[0] if upcoming else None
    last = find_last_finished(matches)
    own_rows = {
        cid: row
        for cid, table in standings.items()
        if team_id is not None and (row := own_standings_row(table, team_id))
    }
    return IbisData(
        matches=tuple(matches),
        live_match=live,
        next_match=nxt,
        upcoming_count=len(upcoming),
        live_value=(live.score_str or NO_GOALS_SCORE) if live else None,
        current_entry=calendar_entry(live or nxt, team_id, team_name),
        calendar_entries=tuple(
            entry
            for m in matches
            if not m.cancelled
            and (entry := calendar_entry(m, team_id, team_name)) is not None
        ),
        last_match=last,
        last_value=result_line(last),
        last_outcome=outcome(last, team_id),
        next_attributes=(
            match_attributes(
                nxt,
                team_id=team_id,
                play=links.get(nxt.match_id) if nxt else None,
                lineup=(lineups or {}).get(nxt.match_id) if nxt else None,
            )
            | (shirt_attributes(nxt) if nxt else {})
        ),
        live_attributes=match_attributes(
            live,
            details.get(live.match_id) if live else None,
            team_id,
            links.get(live.match_id) if live else None,
            lineup=(lineups or {}).get(live.match_id) if live else None,
        ),
        last_attributes=_last_attributes(
            last, team_id, links.get(last.match_id) if last else None
        ),
        calendar_attributes=calendar_attributes(live, nxt, len(upcoming)),
        next_picture=picture(nxt, team_id),
        live_picture=picture(live, team_id),
        last_picture=picture(last, team_id),
        standings=standings,
        own_rows=own_rows,
        standings_attributes={
            cid: standings_attributes(table, own_rows.get(cid))
            for cid, table in standings.items()
        },
        standings_values={cid: row.position for cid, row in own_rows.items()},
        players=players,
        player_values={pid: p.points for pid, p in players.items()},
        player_pictures={pid: p.image_url for pid, p in players.items() if p.image_url},
        player_attributes={pid: player_attributes(p) for pid, p in players.items()},
        team_logo=team_logo(matches, team_id),
        play_value=play_replays[0].title if play_replays else None,
        play_attributes=play_attributes(play_replays),
        squad_count=len(team_info.players) if team_info else None,
        squad_attributes=squad_attributes(team_info) if team_info else {},
    )


def _last_attributes(
    last: Match | None, team_id: int | None, play: PlayGame | None = None
) -> dict[str, AttrValue]:
    attrs = match_attributes(last, team_id=team_id, play=play)
    if last is not None:
        attrs["result_published"] = (
            last.home_score is not None and last.away_score is not None
        )
    result = outcome(last, team_id)
    if result is not None:
        attrs["outcome"] = str(result)
    return attrs


# -------------------------------------------------------------- events


def _event_time(minute: int, second: int) -> str:
    return f"{minute:02d}:{second:02d}"


def _goal_event(
    match: Match,
    goal: GoalEvent,
    event_type: EventType,
    player: str,
    player_id: int | None,
) -> IbisEvent:
    is_goal = event_type is EventType.GOAL
    return IbisEvent(
        type=event_type,
        match=match.title,
        match_id=match.match_id,
        score=f"{goal.home_goals} – {goal.away_goals}",
        period=goal.period,
        time=_event_time(goal.minute, goal.second),
        event_id=goal.event_id,
        player=player,
        player_id=player_id,
        team=event_team(match, goal.team_name, goal.is_home_team),
        assist=(goal.assist_name or None) if is_goal else None,
        assist_id=goal.assist_id if is_goal and goal.assist_name else None,
    )


def event_team(match: Match, name: str, is_home: bool | None) -> str:
    """Lagnamn för en händelse: från händelsen, annars från hemma/borta."""
    if name:
        return name
    if is_home is True:
        return match.home_team
    if is_home is False:
        return match.away_team
    return ""


def goal_events(match: Match, goals: Iterable[GoalEvent]) -> list[IbisEvent]:
    """Ett event för målskytten och ett för assisterande spelare (om någon).

    Målets event har även assist/assist_id, så en notis kan visa båda i ett.
    Assistens eget event finns kvar för automationer som följer en spelare.
    """
    result: list[IbisEvent] = []
    for goal in goals:
        result.append(
            _goal_event(match, goal, EventType.GOAL, goal.scorer_name, goal.scorer_id)
        )
        if goal.assist_name:
            result.append(
                _goal_event(
                    match, goal, EventType.ASSIST, goal.assist_name, goal.assist_id
                )
            )
    return result


def penalty_events(match: Match, penalties: Iterable[PenaltyEvent]) -> list[IbisEvent]:
    return [
        IbisEvent(
            type=EventType.PENALTY,
            match=match.title,
            match_id=match.match_id,
            score=match.score_str,
            period=p.period,
            time=_event_time(p.minute, p.second),
            event_id=p.event_id,
            player=p.player_name or None,
            player_id=p.player_id,
            team=event_team(match, p.team_name, p.is_home_team),
            penalty=p.penalty or None,
        )
        for p in penalties
    ]


_STATUS_EVENTS: Final[dict[tuple[MatchStatus, MatchStatus], EventType]] = {
    (MatchStatus.PLANNED, MatchStatus.IN_PROGRESS): EventType.MATCH_STARTED,
    (MatchStatus.UNKNOWN, MatchStatus.IN_PROGRESS): EventType.MATCH_STARTED,
    (MatchStatus.IN_PROGRESS, MatchStatus.INTERMISSION): EventType.PERIOD_ENDED,
    (MatchStatus.INTERMISSION, MatchStatus.IN_PROGRESS): EventType.PERIOD_STARTED,
    (MatchStatus.IN_PROGRESS, MatchStatus.FINISHED): EventType.MATCH_ENDED,
    (MatchStatus.INTERMISSION, MatchStatus.FINISHED): EventType.MATCH_ENDED,
    # Hela matchen missad (API:et nere eller okänd status under matchen):
    # slutsignalen skickas ändå när resultatet dyker upp.
    (MatchStatus.UNKNOWN, MatchStatus.FINISHED): EventType.MATCH_ENDED,
    (MatchStatus.PLANNED, MatchStatus.FINISHED): EventType.MATCH_ENDED,
}


def status_period(event_type: EventType, match: Match, known: int | None) -> int | None:
    """Periodnummer för en statushändelse.

    known är den period som pågick enligt tidigare händelser (räknat från
    avspark och periodstarter, eller högsta period bland mål/utvisningar).
    Periodresultaten (IntermediateResults) anger hur många perioder som är
    avslutade. None om det inte går att avgöra.
    """
    current = max(known or 0, len(match.period_scores))
    if event_type is EventType.MATCH_STARTED:
        return 1
    if event_type is EventType.PERIOD_STARTED:
        # Efter en paus är det minst period 2.
        return max(current + 1, 2)
    return current or None


def status_events(
    old: Iterable[Match],
    new: Iterable[Match],
    periods: Mapping[int, int] | None = None,
) -> list[IbisEvent]:
    """Event för avspark, periodpaus, periodstart och slutsignal.

    periods: pågående period per match-ID, om den är känd.
    """
    before = {m.match_id: m.status for m in old}
    known = periods or {}
    result: list[IbisEvent] = []
    for match in new:
        previous = before.get(match.match_id)
        if previous is None:
            continue
        event_type = _STATUS_EVENTS.get((previous, match.status))
        if event_type is not None:
            result.append(
                IbisEvent(
                    type=event_type,
                    match=match.title,
                    match_id=match.match_id,
                    score=match.score_str,
                    period=status_period(event_type, match, known.get(match.match_id)),
                )
            )
    return result


def _changes(
    prev: Match, match: Match
) -> list[tuple[ChangeType, str | None, str | None]]:
    found: list[tuple[ChangeType, str | None, str | None]] = []
    if prev.dt != match.dt and not match.is_finished:
        found.append(
            (
                ChangeType.TIME,
                prev.dt.isoformat() if prev.dt else None,
                match.dt.isoformat() if match.dt else None,
            )
        )
    if prev.venue != match.venue and prev.venue and match.venue:
        found.append((ChangeType.VENUE, prev.venue, match.venue))
    if match.cancelled and not prev.cancelled:
        found.append((ChangeType.CANCELLED, None, None))
    if match.postponed and not prev.postponed:
        found.append((ChangeType.POSTPONED, None, None))
    return found


def schedule_changes(old: Iterable[Match], new: Iterable[Match]) -> list[MatchChange]:
    """Ändrad tid eller hall, eller nyss inställd/uppskjuten match."""
    before = {m.match_id: m for m in old}
    return [
        MatchChange(kind, match.title, match.match_id, old_value, new_value)
        for match in new
        if (prev := before.get(match.match_id)) is not None
        for kind, old_value, new_value in _changes(prev, match)
    ]


def newly_finished(old: Iterable[Match], new: Iterable[Match]) -> bool:
    """True om någon match blivit avslutad sedan förra uppdateringen."""
    before = {m.match_id: m.is_finished for m in old}
    return any(m.is_finished and before.get(m.match_id) is False for m in new)


def stats_url(object_type: ObjectType, season_id: int, object_id: int) -> str:
    """Länk till lagets spelprogram, hallens eller spelarens sida på
    stats.innebandy.se."""
    if object_type is ObjectType.TEAM:
        return f"{STATS_BASE}/sasong/{season_id}/lag/{object_id}/spelprogram"
    if object_type is ObjectType.PLAYER:
        return f"{STATS_BASE}/spelare/{object_id}"
    return f"{STATS_BASE}/sasong/{season_id}/anlaggning/{object_id}"


def standings_due(
    competition_ids: Iterable[int],
    empty_since: Mapping[int, float],
    now: float,
    recheck: float,
) -> list[int]:
    """Tävlingar vars tabell ska hämtas: alla utom de som nyligen var tomma."""
    return [
        cid
        for cid in competition_ids
        if cid not in empty_since or now - empty_since[cid] >= recheck
    ]


def match_url(season_id: int, competition_id: int | None, match_id: int) -> str | None:
    """Länk till matchsidan på stats.innebandy.se (kräver tävlingens ID)."""
    if not competition_id:
        return None
    return f"{STATS_BASE}/sasong/{season_id}/serie/{competition_id}/match/{match_id}"


_PLAYER_REF: Final = re.compile(r"^(?:.*/spelare/)?(\d+)/?(?:[?#].*)?$")


def parse_player_ref(text: str) -> int | None:
    """Spelar-ID ur ett ID eller en länk som .../spelare/123456."""
    match = _PLAYER_REF.match(text.strip())
    if match is None:
        return None
    player_id = int(match.group(1))
    return player_id if player_id > 0 else None


def _sum_or_none(values: Iterable[int | None]) -> int | None:
    """Summa, eller None om inget värde förs."""
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def build_player_data(
    profile: PlayerProfile, career: Sequence[CareerRow] = ()
) -> PlayerData:
    """Attribut för spelarens sensorer.

    Aktuell säsong är den som API:et markerar som aktuell, annars den senaste.
    """
    season_rows = [r for r in career if r.current]
    if not season_rows and career:
        latest = max(r.season_id for r in career)
        season_rows = [r for r in career if r.season_id == latest]
    competitions: list[AttrRow] = [
        {
            "competition": r.competition,
            "team": r.team,
            "matches": r.matches,
            "goals": r.goals,
            "assists": r.assists,
            "points": r.points,
            "penalty_minutes": r.penalty_minutes,
        }
        for r in season_rows
    ]
    season_attributes: dict[str, AttrValue] = {
        "season": season_rows[0].season if season_rows else None,
        "goals": _sum_or_none(r.goals for r in season_rows),
        "assists": _sum_or_none(r.assists for r in season_rows),
        "penalty_minutes": _sum_or_none(r.penalty_minutes for r in season_rows),
        "teams": sorted({r.team for r in season_rows if r.team}),
        "competitions": competitions,
    }
    seasons: dict[int, list[CareerRow]] = {}
    for r in career:
        seasons.setdefault(r.season_id, []).append(r)
    career_rows: list[AttrRow] = [
        {
            "season": rows[0].season,
            "matches": sum(r.matches for r in rows),
            "goals": _sum_or_none(r.goals for r in rows),
            "assists": _sum_or_none(r.assists for r in rows),
            "points": _sum_or_none(r.points for r in rows),
        }
        for _, rows in sorted(seasons.items(), reverse=True)
    ]
    current = profile.current_license
    club_attributes: dict[str, AttrValue] = {
        "license": current.license_type if current else None,
        "license_season": current.season if current else None,
        "seasons": [lic.season for lic in profile.licenses if lic.season],
    }
    points_attributes: dict[str, AttrValue] = {
        "matches": profile.matches,
        "goals": profile.goals,
        "assists": profile.assists,
        "penalty_minutes": profile.penalty_minutes,
        "number": profile.number,
        "position": profile.position or None,
        "captain": profile.captain,
        "career": career_rows,
    }
    return PlayerData(
        profile=profile,
        season=season_rows[0].season if season_rows else None,
        season_matches=sum(r.matches for r in season_rows) if season_rows else None,
        season_points=_sum_or_none(r.points for r in season_rows),
        season_attributes=season_attributes,
        club_attributes=club_attributes,
        points_attributes=points_attributes,
        club_logo=current.club_logo if current else None,
    )


# ---------------------------------------------------------- Innebandy Play

PLAY_MATCH_TOLERANCE: Final = timedelta(minutes=15)


def pick_play_channel(
    results: Sequence[Mapping[str, Any]], team_name: str
) -> str | None:
    """Lagkanal på Innebandy Play för ett lag: samma namn, annars ensam träff."""
    wanted = " ".join(team_name.lower().split())
    exact = [
        r
        for r in results
        if " ".join(str(r.get("name") or "").lower().split()) == wanted
    ]
    candidates = exact or list(results)
    if len(candidates) != 1:
        return None
    slug = str(candidates[0].get("slug") or "").strip()
    return slug or None


def parse_play_channel(text: str) -> str:
    """Kanalens namn ur en länk (play.innebandy.se/kanal/...) eller ett namn."""
    text = text.strip().rstrip("/")
    if "://" in text:
        text = text.split("://", 1)[1]
    parts = [p for p in text.split("/") if p]
    if parts and "." in parts[0]:
        parts = parts[1:]
    return parts[0].lower() if parts else ""


def link_play_games(
    matches: Iterable[Match], games: Iterable[PlayGame]
) -> dict[int, PlayGame]:
    """Koppla Play-matcher till förbundets matcher via starttiden.

    Lagkanalen innehåller bara lagets matcher, så samma starttid (inom
    PLAY_MATCH_TOLERANCE) räcker.
    """
    timed = [(g.start, g) for g in games if g.start is not None]
    links: dict[int, PlayGame] = {}
    for match in matches:
        if match.dt is None:
            continue
        start = match.dt
        near = [
            (abs(t - start), g)
            for t, g in timed
            if abs(t - start) <= PLAY_MATCH_TOLERANCE
        ]
        if near:
            links[match.match_id] = min(near, key=lambda pair: pair[0])[1]
    return links


def play_events(
    previous_games: Iterable[PlayGame],
    games: Iterable[PlayGame],
    previous_replays: Iterable[PlayGame] | None,
    replays: Iterable[PlayGame],
    links: Mapping[int, PlayGame],
    matches: Iterable[Match],
) -> list[IbisEvent]:
    """Händelser när en sändning startar och när en ny höjdpunkt finns.

    previous_replays None betyder att repriserna inte hämtats tidigare;
    då skickas inga höjdpunkter (annars blir det en notis per gammal video).
    """
    match_for = {g.ident: mid for mid, g in links.items()}
    by_id = {m.match_id: m for m in matches}
    titles = {mid: m.title for mid, m in by_id.items()}
    was_live = {g.ident for g in previous_games if g.is_live}
    events: list[IbisEvent] = []
    for game in games:
        if game.is_live and game.ident not in was_live:
            match_id = match_for.get(game.ident, 0)
            events.append(
                IbisEvent(
                    type=EventType.BROADCAST_STARTED,
                    match=titles.get(match_id, game.title),
                    match_id=match_id,
                    score=by_id[match_id].score_str if match_id in by_id else None,
                    url=game.url,
                )
            )
    if previous_replays is not None:
        seen = {g.highlight_url for g in previous_replays if g.highlight_url}
        for game in replays:
            if game.highlight_url and game.highlight_url not in seen:
                match_id = match_for.get(game.ident, 0)
                events.append(
                    IbisEvent(
                        type=EventType.HIGHLIGHT,
                        match=titles.get(match_id, game.title),
                        match_id=match_id,
                        score=by_id[match_id].score_str if match_id in by_id else None,
                        url=game.highlight_url,
                    )
                )
    return events


def play_attributes(replays: Sequence[PlayGame]) -> dict[str, AttrValue]:
    """Attribut för sensorn Innebandy Play: senaste repris och en lista."""
    if not replays:
        return {}
    latest = replays[0]
    rows: list[AttrRow] = [
        {
            "title": g.title,
            "url": g.url,
            "highlight_url": g.highlight_url,
            "start_time": g.start.isoformat() if g.start else None,
        }
        for g in replays[:10]
    ]
    return {
        "url": latest.url,
        "highlight_url": latest.highlight_url,
        "start_time": latest.start.isoformat() if latest.start else None,
        "duration": latest.duration,
        "replays": rows,
    }


PLAY_SEASON_MARGIN: Final = timedelta(days=14)


def season_replays(
    replays: Sequence[PlayGame], matches: Iterable[Match]
) -> list[PlayGame]:
    """Bara repriser från den här säsongen.

    Säsongens början tas från lagets tidigaste match (med marginal för
    träningsmatcher och cuper strax före). Utan matcher behålls alla.
    """
    starts = [m.dt for m in matches if m.dt is not None]
    if not starts:
        return list(replays)
    earliest = min(starts) - PLAY_SEASON_MARGIN
    return [g for g in replays if g.start is not None and g.start >= earliest]


def lineup_matches(
    matches: Iterable[Match], team_id: int | None, now: datetime
) -> list[Match]:
    """Lagets kommande matcher där laguppställningen ska kontrolleras:
    inom LINEUP_WARNING (tre dygn) före avspark, inte inställda eller
    uppskjutna."""
    if team_id is None:
        return []
    window = timedelta(seconds=LINEUP_WARNING)
    return [
        m
        for m in matches
        if m.status is MatchStatus.PLANNED
        and m.dt is not None
        and now < m.dt <= now + window
        and not m.cancelled
        and not m.postponed
        and team_id in (m.home_team_id, m.away_team_id)
    ]


def started_lineup_matches(
    matches: Iterable[Match], team_id: int | None
) -> list[Match]:
    """Lagets pågående matcher (laguppställningen hämtas en gång vid start)."""
    if team_id is None:
        return []
    return [
        m
        for m in matches
        if m.status in (MatchStatus.IN_PROGRESS, MatchStatus.INTERMISSION)
        and team_id in (m.home_team_id, m.away_team_id)
    ]


def own_lineup_count(match: Match, team_id: int, counts: tuple[int, int]) -> int:
    """Antal inlagda spelare för det egna laget."""
    return counts[0] if match.home_team_id == team_id else counts[1]


def next_lineup_check(
    matches: Iterable[Match], team_id: int | None, now: datetime
) -> float | None:
    """Sekunder tills nästa match går in i påminnelsefönstret (för att
    vakna i tid även när det annars är långt mellan uppdateringarna)."""
    if team_id is None:
        return None
    window = timedelta(seconds=LINEUP_WARNING)
    starts = [
        m.dt - window
        for m in matches
        if m.status is MatchStatus.PLANNED
        and m.dt is not None
        and m.dt - window > now
        and not m.cancelled
        and not m.postponed
        and team_id in (m.home_team_id, m.away_team_id)
    ]
    return (min(starts) - now).total_seconds() if starts else None


def lineup_event(match: Match, team: str) -> IbisEvent:
    """Påminnelse: laget (team) har inte lagt in några spelare.

    team skiljer påminnelserna åt när två bevakade lag möts.
    """
    return IbisEvent(
        type=EventType.LINEUP_MISSING,
        match=match.title,
        match_id=match.match_id,
        score=None,
        time=match.dt.isoformat() if match.dt else None,
        team=team,
    )
