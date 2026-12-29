"""Tester för live/nästa-match-beräkning i summaries.py.

Ren logik, inga HA- eller nätverksberoenden – detta är den kod som
tidigare låg i entity-properties och flyttades hit för att bli testbar.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from custom_components.innebandy import summaries
from custom_components.innebandy.const import (
    ChangeType,
    EventType,
    MatchStatus,
    ObjectType,
    Outcome,
)
from custom_components.innebandy.models import (
    GoalEvent,
    Match,
    MatchDetail,
    PenaltyEvent,
    Standings,
    StandingsRow,
)
from custom_components.innebandy.summaries import (
    build_ibis_data,
    find_live_match,
    find_upcoming,
    matches_in_range,
)

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


def _match(**overrides: Any) -> Match:
    base: dict[str, Any] = {
        "match_id": 1,
        "status": MatchStatus.PLANNED,
        "dt": NOW + timedelta(days=1),
        "home_team": "Testlag A",
        "away_team": "Testlag B",
        "home_score": None,
        "away_score": None,
        "has_final": False,
        "cancelled": False,
        "postponed": False,
        "time_missing": False,
        "venue": "Testhallen",
        "competition": "Div 4",
        "season_id": 44,
        "broadcast_url": None,
    }
    base.update(overrides)
    return Match(**base)


def test_find_live_match_returns_the_live_one() -> None:
    matches = [
        _match(match_id=1, status=MatchStatus.PLANNED),
        _match(match_id=2, status=MatchStatus.IN_PROGRESS),
    ]
    live = find_live_match(matches)
    assert live is not None
    assert live.match_id == 2


def test_find_live_match_none_when_no_live() -> None:
    matches = [_match(status=MatchStatus.PLANNED), _match(status=MatchStatus.FINISHED)]
    assert find_live_match(matches) is None


def test_find_upcoming_excludes_past_finished_cancelled_postponed() -> None:
    matches = [
        _match(match_id=1, dt=NOW - timedelta(days=1)),  # redan passerad
        _match(match_id=2, dt=NOW + timedelta(days=1)),  # ska vara med
        _match(match_id=3, status=MatchStatus.FINISHED, dt=NOW + timedelta(days=2)),
        _match(match_id=4, cancelled=True, dt=NOW + timedelta(days=3)),
        _match(match_id=5, postponed=True, dt=NOW + timedelta(days=4)),
    ]
    upcoming = find_upcoming(matches, NOW)
    assert [m.match_id for m in upcoming] == [2]


def test_find_upcoming_sorted_by_time() -> None:
    matches = [
        _match(match_id=1, dt=NOW + timedelta(days=3)),
        _match(match_id=2, dt=NOW + timedelta(days=1)),
    ]
    upcoming = find_upcoming(matches, NOW)
    assert [m.match_id for m in upcoming] == [2, 1]


def test_find_upcoming_ignores_matches_without_time() -> None:
    matches = [_match(match_id=1, dt=None)]
    assert find_upcoming(matches, NOW) == []


def test_build_ibis_data_combines_live_and_next() -> None:
    matches = [
        _match(match_id=1, status=MatchStatus.IN_PROGRESS, dt=NOW),
        _match(match_id=2, dt=NOW + timedelta(days=1)),
    ]
    data = build_ibis_data(matches, NOW)
    assert data.live_match is not None
    assert data.live_match.match_id == 1
    assert data.next_match is not None
    assert data.next_match.match_id == 2
    assert data.upcoming_count == 1


def test_build_ibis_data_empty_input() -> None:
    data = build_ibis_data([], NOW)
    assert data.live_match is None
    assert data.next_match is None
    assert data.upcoming_count == 0


def test_matches_in_range_filters_by_overlap() -> None:
    matches = (
        _match(match_id=1, dt=NOW),
        _match(match_id=2, dt=NOW + timedelta(days=10)),
    )
    result = matches_in_range(
        matches, NOW - timedelta(hours=1), NOW + timedelta(hours=1)
    )
    assert [m.match_id for m in result] == [1]


def test_matches_in_range_skips_cancelled() -> None:
    matches = (_match(match_id=1, dt=NOW, cancelled=True),)
    result = matches_in_range(
        matches, NOW - timedelta(hours=1), NOW + timedelta(hours=1)
    )
    assert result == []


def test_matches_in_range_skips_matches_without_time() -> None:
    matches = (_match(match_id=1, dt=None),)
    result = matches_in_range(
        matches, NOW - timedelta(hours=1), NOW + timedelta(hours=1)
    )
    assert result == []


# ------------------------------------------------ säsong och live-merge


def test_pick_current_season_foredrar_iscurrentseason():
    raw = [{"SeasonID": 45}, {"SeasonID": 44, "IsCurrentSeason": True}]
    assert summaries.pick_current_season(raw) == 44


def test_pick_current_season_hogsta_id_som_fallback():
    assert summaries.pick_current_season([{"SeasonID": 43}, {"SeasonID": 44}]) == 44


def test_pick_current_season_okand_form():
    assert summaries.pick_current_season({"x": 1}) is None
    assert summaries.pick_current_season([{"Name": "x"}]) is None


def test_merge_by_id_ersatter_samma_match():
    old = (_match(match_id=1), _match(match_id=2))
    fresh = [_match(match_id=1, home_score=3, away_score=0)]

    merged = summaries.merge_by_id(old, fresh)

    assert {m.match_id for m in merged} == {1, 2}
    assert next(m for m in merged if m.match_id == 1).home_score == 3


def test_is_active_fonster_kring_avspark():
    match = _match(dt=NOW + timedelta(minutes=20))
    assert summaries.is_active(match, NOW)
    assert not summaries.is_active(_match(dt=NOW + timedelta(hours=2)), NOW)
    assert not summaries.is_active(
        _match(dt=NOW - timedelta(hours=1), status=MatchStatus.FINISHED), NOW
    )
    assert summaries.is_active(_match(status=MatchStatus.INTERMISSION), NOW)


def test_active_competition_ids():
    matches = (
        _match(match_id=1, status=MatchStatus.IN_PROGRESS, competition_id=7),
        _match(match_id=2, competition_id=8),
    )
    assert summaries.active_competition_ids(matches, NOW) == {7}


def test_intermission_raknas_som_live():
    assert _match(status=MatchStatus.INTERMISSION).is_live
    assert _match(status=MatchStatus.IN_PROGRESS).is_live
    assert not _match(status=MatchStatus.PLANNED).is_live


# --------------------------------------------------- senaste resultat


def _finished(home: int, away: int, **kw: Any) -> Match:
    base: dict[str, Any] = {
        "status": MatchStatus.FINISHED,
        "dt": NOW - timedelta(days=1),
        "home_score": home,
        "away_score": away,
        "home_team_id": 111111,
        "away_team_id": 222222,
    }
    return _match(**{**base, **kw})


def test_outcome_for_hemma_och_borta():
    assert summaries.outcome(_finished(3, 1), 111111) is Outcome.WIN
    assert summaries.outcome(_finished(3, 1), 222222) is Outcome.LOSS
    assert summaries.outcome(_finished(2, 2), 111111) is Outcome.DRAW
    assert summaries.outcome(_finished(3, 1), None) is None


def test_last_match_och_attribut():
    old = _finished(1, 0, match_id=1, dt=NOW - timedelta(days=7))
    new = _finished(4, 2, match_id=2, period_scores=((1, 1), (3, 1)))

    data = summaries.build_ibis_data([old, new], NOW, team_id=111111)

    assert data.last_match is new
    assert data.last_outcome is Outcome.WIN
    assert data.last_attributes["outcome"] == "win"
    assert data.last_attributes["period_scores"] == ["1 – 1", "3 – 1"]


def test_match_attributes_extra_falt():
    match = _match(
        venue_latitude=59.3,
        venue_longitude=18.0,
        referees=("Domare A", "Domare B"),
        broadcast_url="https://example.invalid/tv",
    )
    attrs = summaries.match_attributes(match)
    assert attrs["latitude"] == 59.3
    assert attrs["referees"] == ["Domare A", "Domare B"]
    assert attrs["broadcast_url"] == "https://example.invalid/tv"
    assert "ticket_url" not in attrs


def test_live_attribut_med_detaljer():
    live = _match(status=MatchStatus.IN_PROGRESS, home_score=1, away_score=0)
    detail = MatchDetail(
        goals=(_goal(1, 1),),
        penalties=(
            PenaltyEvent(5, 1, 1, 3, 0, None, "Spelare B", "Slag", "Testlag B"),
        ),
        shots_home=10,
        shots_away=4,
    )

    data = summaries.build_ibis_data([live], NOW, details={live.match_id: detail})

    assert data.live_attributes["shots_home"] == 10
    assert data.live_attributes["penalties_away"] == 1
    assert data.live_attributes["last_goal"] == "Spelare Test (Testlag A)"


def test_picture_visar_motstandaren():
    match = _match(home_team_id=1, away_team_id=2, home_logo="h.png", away_logo="a.png")
    # Bevakat lag borta: motståndaren är hemmalaget, och tvärtom.
    assert summaries.picture(match, 2) == "h.png"
    assert summaries.picture(match, 1) == "a.png"
    # Hall: inget eget lag, hemmalagets logga.
    assert summaries.picture(match, None) == "h.png"
    assert summaries.own_logo(match, 2) == "a.png"
    assert summaries.opponent_logo(match, 2) == "h.png"
    assert summaries.own_logo(match, None) is None


def test_team_logo_och_matchattribut():
    away = _match(
        match_id=1, home_team_id=5, away_team_id=2, home_logo="x.png", away_logo="a.png"
    )
    assert summaries.team_logo([away], 2) == "a.png"
    assert summaries.team_logo([away], None) is None

    match = replace(away, competition_id=900001, season_id=44)
    attrs = summaries.match_attributes(match, team_id=2)
    assert attrs["own_logo"] == "a.png"
    assert attrs["opponent_logo"] == "x.png"
    assert attrs["url"] == "https://stats.innebandy.se/sasong/44/serie/900001/match/1"


def test_calendar_entry_har_lank_till_matchen():
    match = replace(_match(match_id=7), competition_id=900001, season_id=44)
    entry = summaries.calendar_entry(match)
    assert entry is not None
    assert entry.description.endswith(
        "\nhttps://stats.innebandy.se/sasong/44/serie/900001/match/7"
    )


# -------------------------------------------------------------- tabell


def test_standings_attribut_och_egen_rad():
    rows = (
        StandingsRow(1, "Testlag A", 1, 12, 5, 4, 0, 1, 20, 8, 12),
        StandingsRow(2, "Testlag B", 2, 9, 5, 3, 0, 2, 15, 10, 5),
    )
    table = Standings(900001, "Testserien", rows)

    data = summaries.build_ibis_data([], NOW, team_id=2, standings={900001: table})

    assert data.own_rows[900001].position == 2
    attrs = data.standings_attributes[900001]
    assert attrs["points"] == 9
    assert attrs["teams"] == 2
    assert attrs["table"][0]["team"] == "Testlag A"


def test_parse_player_entries():
    assert summaries.parse_player_entries("3, 1 2 3") == ([1, 2, 3], [])
    assert summaries.parse_player_entries("") == ([], [])
    assert summaries.parse_player_entries(
        "444444, https://stats.innebandy.se/spelare/555555; Spelare Test\nAnna Test,"
        " Spelare Test"
    ) == ([444444, 555555], ["Spelare Test", "Anna Test"])
    assert summaries.parse_player_entries("12a") == ([], ["12a"])


def test_pick_team_player():
    results = [
        {"ObjectID": 1, "Name": "Spelare Test", "SecondaryObjectName": "Annan IK"},
        {"ObjectID": 2, "Name": "Spelare Test", "SecondaryObjectName": "Testklubb IF "},
    ]
    # Föreningen i lagets namn avgör.
    assert summaries.pick_team_player(results, "Testklubb IF P2014") == (2, 1)
    # Ingen träff i lagets förening och flera träffar: inte entydigt.
    assert summaries.pick_team_player(results, "Tredje BK") == (None, 2)
    # En enda träff används även om föreningen inte matchar.
    assert summaries.pick_team_player(results[:1], "Tredje BK") == (1, 1)
    assert summaries.pick_team_player([], "Testklubb IF") == (None, 0)


# -------------------------------------------------------------- events


def _goal(event_id: int, home: int, assist: bool = True) -> GoalEvent:
    return GoalEvent(
        event_id=event_id,
        match_id=1,
        period=2,
        minute=4,
        second=7,
        scorer_id=333333,
        scorer_name="Spelare Test",
        assist_id=444444 if assist else None,
        assist_name="Spelare Assist" if assist else None,
        team_name="Testlag A",
        is_home_team=True,
        home_goals=home,
        away_goals=1,
    )


def test_goal_events_mal_och_assist():
    events = summaries.goal_events(_match(), [_goal(10, 2)])

    assert [e.type for e in events] == [EventType.GOAL, EventType.ASSIST]
    data = events[0].as_event_data()
    assert data["player"] == "Spelare Test"
    assert data["player_id"] == 333333
    assert data["score"] == "2 – 1"
    assert data["time"] == "04:07"
    assert events[1].as_event_data()["player"] == "Spelare Assist"
    # Målet bär även assisten, så en notis kan visa båda.
    assert data["assist"] == "Spelare Assist"
    assert data["assist_id"] is not None
    assert events[1].as_event_data()["assist"] is None


def test_goal_events_utan_assist():
    events = summaries.goal_events(_match(), [_goal(11, 1, assist=False)])
    assert len(events) == 1
    assert events[0].as_event_data()["assist"] is None
    assert events[0].as_event_data()["assist_id"] is None


def test_penalty_events():
    penalty = PenaltyEvent(5, 1, 1, 3, 9, 555, "Spelare B", "Slag", "Testlag B")
    event = summaries.penalty_events(_match(), [penalty])[0].as_event_data()
    assert event["type"] == "penalty"
    assert event["penalty"] == "Slag"
    assert event["time"] == "03:09"


def test_status_events():
    old = [
        _match(match_id=1, status=MatchStatus.PLANNED),
        _match(match_id=2, status=MatchStatus.IN_PROGRESS),
        _match(match_id=3, status=MatchStatus.INTERMISSION),
        _match(match_id=4, status=MatchStatus.IN_PROGRESS),
    ]
    new = [
        _match(match_id=1, status=MatchStatus.IN_PROGRESS),
        _match(match_id=2, status=MatchStatus.INTERMISSION),
        _match(match_id=3, status=MatchStatus.IN_PROGRESS),
        _match(match_id=4, status=MatchStatus.FINISHED, home_score=2, away_score=1),
        _match(match_id=5, status=MatchStatus.IN_PROGRESS),
    ]

    events = summaries.status_events(old, new)

    assert [(e.match_id, e.type) for e in events] == [
        (1, EventType.MATCH_STARTED),
        (2, EventType.PERIOD_ENDED),
        (3, EventType.PERIOD_STARTED),
        (4, EventType.MATCH_ENDED),
    ]
    assert events[3].score == "2 – 1"
    # Utan känd period: avspark är period 1, periodstart minst period 2.
    assert [e.period for e in events] == [1, None, 2, None]


def test_status_events_periodnummer():
    old = [
        _match(match_id=2, status=MatchStatus.IN_PROGRESS),
        _match(match_id=3, status=MatchStatus.INTERMISSION),
        _match(match_id=4, status=MatchStatus.IN_PROGRESS),
    ]
    new = [
        _match(match_id=2, status=MatchStatus.INTERMISSION),
        _match(match_id=3, status=MatchStatus.IN_PROGRESS),
        _match(match_id=4, status=MatchStatus.FINISHED),
    ]
    events = summaries.status_events(old, new, {2: 1, 3: 2, 4: 3})
    # Paus efter period 1, start av period 3, slutsignal efter period 3.
    assert [e.period for e in events] == [1, 3, 3]


def test_status_period_fran_periodresultat():
    match = _match(status=MatchStatus.INTERMISSION)
    match = replace(match, period_scores=((1, 0), (0, 2)))
    assert summaries.status_period(EventType.PERIOD_ENDED, match, None) == 2
    assert summaries.status_period(EventType.PERIOD_STARTED, match, None) == 3
    # Den högre av känd period och periodresultat används.
    assert summaries.status_period(EventType.PERIOD_STARTED, match, 1) == 3
    assert summaries.status_period(EventType.MATCH_STARTED, match, 2) == 1


def test_schedule_changes():
    old = [
        _match(match_id=1),
        _match(match_id=2),
        _match(match_id=3),
    ]
    new = [
        _match(match_id=1, dt=NOW + timedelta(days=3)),
        _match(match_id=2, venue="Annan hall"),
        _match(match_id=3, cancelled=True),
    ]

    changes = summaries.schedule_changes(old, new)

    assert [(c.match_id, c.change) for c in changes] == [
        (1, ChangeType.TIME),
        (2, ChangeType.VENUE),
        (3, ChangeType.CANCELLED),
    ]
    assert changes[1].as_event_data()["new"] == "Annan hall"


def test_newly_finished():
    old = [_match(match_id=1, status=MatchStatus.IN_PROGRESS)]
    new = [_match(match_id=1, status=MatchStatus.FINISHED)]
    assert summaries.newly_finished(old, new)
    assert not summaries.newly_finished(new, new)


def test_search_label_skiljer_likadana_namn():
    result = {"ObjectID": 467, "Name": "Testhallen", "SecondaryObjectName": "Testort"}
    assert summaries.search_label(result, 12) == "Testhallen – Testort (12) #467"
    assert summaries.search_label({"ObjectID": 5, "Name": "Hall"}, None) == "Hall #5"
    same = {"ObjectID": 6, "Name": "Hall", "SecondaryObjectName": "Hall"}
    assert summaries.search_label(same, 0) == "Hall (0) #6"


def test_calendar_entry_och_live_value():
    live = _match(status=MatchStatus.IN_PROGRESS)
    data = summaries.build_ibis_data([live], NOW)

    assert data.live_value == "0 – 0"  # pågående utan mål
    assert data.current_entry is not None
    assert data.current_entry.summary.startswith("🔴 ")
    assert len(data.calendar_entries) == 1


def test_entries_in_range_och_installda_utelamnas():
    first = _match(match_id=1, dt=NOW + timedelta(days=1))
    cancelled = _match(match_id=2, dt=NOW + timedelta(days=2), cancelled=True)
    data = summaries.build_ibis_data([first, cancelled], NOW)

    found = summaries.entries_in_range(
        data.calendar_entries, NOW, NOW + timedelta(days=3)
    )
    assert len(found) == 1
    assert summaries.entries_in_range(data.calendar_entries, NOW, NOW) == []


def test_team_label():
    assert summaries.team_label("Testlag A", "") == "Testlag A"
    assert summaries.team_label("Testlag A", "Testlag A P2014B") == "Testlag A P2014B"
    assert summaries.team_label("Testlag A", "P2014B") == "Testlag A (P2014B)"
    assert summaries.team_label("Testlag A (B)", "Testlag") == "Testlag A (B)"


def test_calendar_entry_visar_lag_och_klass():
    match = _match(
        home_team="Testlag A",
        home_team_short="P2014B",
        home_team_id=111111,
        away_team="Testlag B",
        away_team_short="Testlag B",
        competition="Testserien",
        age_category="Pojkar 12",
    )

    entry = summaries.calendar_entry(match)
    assert entry is not None
    assert entry.summary == "Pojkar 12 · Testlag A (P2014B) – Testlag B"
    assert entry.description == "Testserien · Pojkar 12"

    own = summaries.calendar_entry(match, 111111, "Testlag A P2014B")
    assert own is not None
    assert own.summary == "Pojkar 12 · Testlag A P2014B – Testlag B"


def test_filter_search_results_alla_ord():
    results = [
        {
            "ObjectID": 1,
            "Name": "Testlag A P2014B",
            "SecondaryObjectName": "Testförening",
        },
        {
            "ObjectID": 2,
            "Name": "Testlag A P2012",
            "SecondaryObjectName": "Testförening",
        },
        {"ObjectID": 3, "Name": "Annat lag"},
    ]
    assert [
        r["ObjectID"]
        for r in summaries.filter_search_results(results, "p2014b testlag")
    ] == [1]
    assert [
        r["ObjectID"] for r in summaries.filter_search_results(results, "testförening")
    ] == [1, 2]
    # Inget matchar filtret: API:ets träffar behålls.
    assert len(summaries.filter_search_results(results, "okänt")) == 3


# ------------------------------------------------------------ schemaläggning


def test_next_update_seconds():
    live = _match(status=MatchStatus.IN_PROGRESS)
    assert summaries.next_update_seconds([live], NOW, 60) == 60

    soon = _match(dt=NOW + timedelta(minutes=50))  # förfönster om 20 min
    assert summaries.next_update_seconds([soon], NOW, 60) == 20 * 60

    today = _match(dt=NOW + timedelta(hours=5))
    assert summaries.next_update_seconds([today], NOW, 60) == 2 * 3600

    far = _match(dt=NOW + timedelta(days=3))
    assert summaries.next_update_seconds([far], NOW, 60) == 24 * 3600
    assert summaries.next_update_seconds([], NOW, 60) == 24 * 3600


def test_detail_due():
    live = _match(status=MatchStatus.IN_PROGRESS, home_score=1, away_score=0)
    scored = _match(status=MatchStatus.IN_PROGRESS, home_score=2, away_score=0)
    paused = _match(status=MatchStatus.INTERMISSION, home_score=1, away_score=0)

    assert summaries.detail_due(live, live, has_detail=False, polls_since=0)
    assert summaries.detail_due(scored, live, has_detail=True, polls_since=0)
    assert summaries.detail_due(paused, live, has_detail=True, polls_since=0)
    assert not summaries.detail_due(live, live, has_detail=True, polls_since=0)
    assert not summaries.detail_due(live, live, has_detail=True, polls_since=1)
    assert summaries.detail_due(live, live, has_detail=True, polls_since=2)


def test_hall_uppdateras_en_gang_per_dygn():
    from custom_components.innebandy.const import POLL_PROFILES, ObjectType

    venue = POLL_PROFILES[ObjectType.VENUE]
    team = POLL_PROFILES[ObjectType.TEAM]
    soon = [_match(dt=NOW + timedelta(minutes=40))]
    live = [_match(status=MatchStatus.IN_PROGRESS)]

    def venue_interval(matches: list[Match]) -> int:
        return summaries.next_update_seconds(
            matches, NOW, 120, venue.near, venue.far, venue.live_polling
        )

    assert venue_interval(soon) == 24 * 3600
    assert venue_interval(live) == 24 * 3600
    assert venue_interval([]) == 24 * 3600
    assert summaries.next_update_seconds(live, NOW, 60, team.near, team.far) == 60
    assert venue.events is False


def test_class_label():
    assert (
        summaries.class_label(_match(competition="Pantamera Pojkar 2015 A Södra"))
        == "Pantamera Pojkar 2015 A Södra"
    )
    assert (
        summaries.class_label(_match(competition="Flickor 2012 Div 1"))
        == "Flickor 2012 Div 1"
    )
    assert summaries.class_label(_match(competition="P14 Stockholm")) == "P14 Stockholm"
    assert summaries.class_label(_match(competition="Herrar Div 3")) == ""
    assert (
        summaries.class_label(_match(competition="Serie", age_category="Pojkar 2014"))
        == "Pojkar 2014"
    )


def test_calendar_entry_med_klass():
    match = _match(
        home_team="Testlag B",
        away_team="Testlag A",
        competition="Pantamera Pojkar 2015 A Södra",
    )
    entry = summaries.calendar_entry(match)
    assert entry is not None
    assert entry.summary == "Pantamera Pojkar 2015 A Södra · Testlag B – Testlag A"
    assert (
        summaries.match_attributes(match)["team_class"]
        == "Pantamera Pojkar 2015 A Södra"
    )


def test_result_line_med_lagnamn():
    match = _match(
        status=MatchStatus.FINISHED,
        dt=NOW - timedelta(days=1),
        home_score=4,
        away_score=2,
        home_team="Testlag A",
        away_team="Testlag B",
    )
    assert summaries.result_line(match) == "Testlag A 4 – 2 Testlag B"
    # Inget publicerat resultat (vanligt i ungdomsserier): matchen visas.
    no_score = _match()
    assert summaries.result_line(no_score) == no_score.title
    assert summaries.result_line(None) is None
    data = summaries.build_ibis_data([match], NOW)
    assert data.last_value == "Testlag A 4 – 2 Testlag B"


def test_squad_attribut():
    from custom_components.innebandy.models import SquadPlayer, TeamInfo, TeamLeader

    info = TeamInfo(
        competitions={},
        players=(SquadPlayer("Spelare Test", 7, "", False, 1, 2, 3, 5),),
        leaders=(TeamLeader("Ledare Test", "Tränare"),),
    )
    data = summaries.build_ibis_data([], NOW, team_info=info)
    assert data.squad_count == 1
    assert data.squad_attributes["players"][0]["position"] is None
    assert data.squad_attributes["leaders"] == [
        {"name": "Ledare Test", "role": "Tränare"}
    ]
    assert summaries.build_ibis_data([], NOW).squad_count is None


def test_class_label_tva_arskullar():
    assert (
        summaries.class_label(_match(competition="Pantamera Flickor 2010/2011 C"))
        == "Pantamera Flickor 2010/2011 C"
    )
    assert (
        summaries.class_label(_match(competition="Pojkar 14/15 Div 2"))
        == "Pojkar 14/15 Div 2"
    )


def test_handelser_far_lag_fran_hemma_borta():
    match = _match(home_team="Testlag A", away_team="Testlag B")
    goal = GoalEvent(1, 1, 1, 2, 0, None, "Spelare B", None, None, "", False, 0, 1)
    penalty = PenaltyEvent(2, 1, 1, 7, 0, None, "Spelare C", "Slag", "", True)

    assert summaries.goal_events(match, [goal])[0].team == "Testlag B"
    assert summaries.penalty_events(match, [penalty])[0].team == "Testlag A"
    assert summaries.event_team(match, "Eget namn", True) == "Eget namn"
    assert summaries.event_team(match, "", None) == ""

    live = _match(
        status=MatchStatus.IN_PROGRESS,
        home_team="Testlag A",
        away_team="Testlag B",
        home_score=0,
        away_score=1,
    )
    detail = MatchDetail(goals=(goal,), penalties=(penalty,))
    data = summaries.build_ibis_data([live], NOW, details={live.match_id: detail})
    assert data.live_attributes["last_goal"] == "Spelare B (Testlag B)"
    assert data.live_attributes["penalties_home"] == 1


def test_stats_url():
    assert (
        summaries.stats_url(ObjectType.TEAM, 44, 111111)
        == "https://stats.innebandy.se/sasong/44/lag/111111/spelprogram"
    )
    assert (
        summaries.stats_url(ObjectType.VENUE, 44, 222222)
        == "https://stats.innebandy.se/sasong/44/anlaggning/222222"
    )
    assert (
        summaries.stats_url(ObjectType.PLAYER, 0, 444444)
        == "https://stats.innebandy.se/spelare/444444"
    )


def test_parse_player_ref():
    assert summaries.parse_player_ref("444444") == 444444
    assert summaries.parse_player_ref(" 444444 ") == 444444
    assert (
        summaries.parse_player_ref("https://stats.innebandy.se/spelare/444444")
        == 444444
    )
    assert summaries.parse_player_ref("stats.innebandy.se/spelare/444444/") == 444444
    assert (
        summaries.parse_player_ref("https://stats.innebandy.se/spelare/444444?x=1")
        == 444444
    )
    assert summaries.parse_player_ref("") is None
    assert summaries.parse_player_ref("abc") is None
    assert summaries.parse_player_ref("0") is None
    assert summaries.parse_player_ref("https://stats.innebandy.se/lag/444444") is None


def test_build_player_data():
    from custom_components.innebandy.models import PlayerLicense, PlayerProfile

    profile = PlayerProfile(
        player_id=444444,
        name="Spelare Test",
        club="Testklubb IF",
        matches=12,
        goals=5,
        assists=3,
        points=8,
        penalty_minutes=2,
        licenses=(
            PlayerLicense(
                44,
                "2026/27",
                "Testklubb IF",
                "https://example.invalid/l.png",
                "Testlicens",
            ),
        ),
    )
    data = summaries.build_player_data(profile)
    assert data.club_attributes == {
        "license": "Testlicens",
        "license_season": "2026/27",
        "seasons": ["2026/27"],
    }
    assert data.points_attributes["goals"] == 5
    assert data.points_attributes["penalty_minutes"] == 2
    assert data.club_logo == "https://example.invalid/l.png"

    empty = summaries.build_player_data(replace(profile, licenses=()))
    assert empty.club_attributes["license"] is None
    assert empty.club_logo is None


def test_build_player_data_karriar():
    from custom_components.innebandy.models import CareerRow, PlayerProfile

    def row(season_id: int, cid: int, matches: int, goals: int | None, current: bool):
        return CareerRow(
            season_id=season_id,
            season=f"S{season_id}",
            competition_id=cid,
            competition=f"Serie {cid}",
            team_id=111111,
            team="Testlag A" if cid % 2 else "Testlag B",
            matches=matches,
            goals=goals,
            assists=None,
            points=goals,
            penalty_minutes=None,
            current=current,
        )

    profile = PlayerProfile(444444, "Spelare Test", "Testklubb IF", 12, 0, 0, 0, 0)
    career = (
        row(44, 900001, 5, None, True),
        row(44, 900002, 4, None, True),
        row(43, 900003, 3, 2, False),
    )
    data = summaries.build_player_data(profile, career)
    assert data.season == "S44"
    assert data.season_matches == 9
    assert data.season_points is None  # förs inte
    assert data.season_attributes["teams"] == ["Testlag A", "Testlag B"]
    competitions = data.season_attributes["competitions"]
    assert isinstance(competitions, list)
    assert len(competitions) == 2
    assert data.points_attributes["career"] == [
        {"season": "S44", "matches": 9, "goals": None, "assists": None, "points": None},
        {"season": "S43", "matches": 3, "goals": 2, "assists": None, "points": 2},
    ]

    # Ingen säsong markerad som aktuell: den senaste används.
    old = tuple(replace(r, current=False) for r in career)
    assert summaries.build_player_data(profile, old).season_matches == 9

    empty = summaries.build_player_data(profile)
    assert empty.season is None
    assert empty.season_matches is None


def test_search_label_spelare_visar_sasong_men_inte_alder():
    result = {
        "ObjectID": 444444,
        "Name": "Spelare Test",
        "SecondaryObjectName": "Testklubb IF",
        "ExtendedObjectInformation": {
            "Age": 11,
            "BirthYear": 2015,
            "LastActiveSeasonName": "2026/27",
        },
    }
    label = summaries.search_label(result, None)
    assert label == "Spelare Test – Testklubb IF (2026/27) #444444"
    assert "2015" not in label
    assert "11" not in label


def test_match_url():
    assert (
        summaries.match_url(44, 900001, 1234567)
        == "https://stats.innebandy.se/sasong/44/serie/900001/match/1234567"
    )
    assert summaries.match_url(44, None, 1234567) is None


def test_standings_due():
    week = 7 * 24 * 3600
    empty = {2: 1000.0, 3: 1000.0 - week}
    # 1 aldrig tom, 2 nyligen tom (hoppas över), 3 tom för en vecka sedan.
    assert summaries.standings_due([1, 2, 3], empty, 1000.0, week) == [1, 3]
    assert summaries.standings_due([], empty, 1000.0, week) == []


def _play(ident: str, start: datetime, **kw: Any):
    from custom_components.innebandy.models import PlayGame

    return PlayGame(
        ident=ident,
        title=f"Spel {ident}",
        start=start,
        url=f"https://play.innebandy.se/testlag-a/games/g/{ident}",
        **kw,
    )


def test_pick_och_parse_play_channel():
    results = [
        {"name": "Testlag A P2014 A", "slug": "testlag-a-p2014-a"},
        {"name": "Testlag A P2014 B ", "slug": "testlag-a-p2014-b"},
    ]
    assert (
        summaries.pick_play_channel(results, "Testlag A  P2014 B")
        == "testlag-a-p2014-b"
    )
    assert summaries.pick_play_channel(results, "Annat lag") is None
    assert summaries.pick_play_channel(results[:1], "Annat lag") == "testlag-a-p2014-a"
    assert (
        summaries.parse_play_channel("https://play.innebandy.se/testlag-a/games/g/x")
        == "testlag-a"
    )
    assert summaries.parse_play_channel("play.innebandy.se/Testlag-A") == "testlag-a"
    assert summaries.parse_play_channel(" testlag-a ") == "testlag-a"
    assert summaries.parse_play_channel("") == ""


def test_link_play_games_via_starttid():
    match = _match(match_id=10)
    near = _play("a", match.dt + timedelta(minutes=5))
    far = _play("b", match.dt + timedelta(hours=2))
    assert summaries.link_play_games([match], [far, near]) == {10: near}
    assert summaries.link_play_games([match], [far]) == {}


def test_play_events_sandning_och_hojdpunkt():
    match = _match(match_id=10)
    before = _play("a", match.dt)
    live = replace(before, is_live=True)
    links = {10: live}
    # Sändningen startar: en händelse med länk till matchen på Play.
    events = summaries.play_events([before], [live], [], [], links, [match])
    assert [(e.type, e.match_id, e.url) for e in events] == [
        (EventType.BROADCAST_STARTED, 10, live.url)
    ]
    # Redan live: ingen ny händelse.
    assert summaries.play_events([live], [live], [], [], links, [match]) == []
    # Ny höjdpunkt efter matchen.
    replay = replace(
        before, is_replay=True, highlight_url="https://play.innebandy.se/x/watch/h"
    )
    events = summaries.play_events([], [], [], [replay], {10: replay}, [match])
    assert [(e.type, e.url) for e in events] == [
        (EventType.HIGHLIGHT, replay.highlight_url)
    ]
    # Första hämtningen (previous_replays None): inga gamla höjdpunkter.
    assert summaries.play_events([], [], None, [replay], {}, [match]) == []


def test_play_attributes_och_matchattribut():
    replay = _play(
        "a", NOW, is_replay=True, highlight_url="https://play.innebandy.se/x/watch/h"
    )
    attrs = summaries.play_attributes([replay])
    assert attrs["url"] == replay.url
    assert attrs["highlight_url"] == replay.highlight_url
    assert len(attrs["replays"]) == 1
    assert summaries.play_attributes([]) == {}
    match_attrs = summaries.match_attributes(_match(), play=replay)
    assert match_attrs["play_url"] == replay.url
    assert match_attrs["highlight_url"] == replay.highlight_url


def test_senaste_resultat_utan_publicerat_resultat():
    from datetime import timedelta as _td

    played = replace(
        _match(match_id=5, status=MatchStatus.FINISHED), dt=NOW - _td(days=2)
    )
    attrs = summaries._last_attributes(played, None)
    assert attrs["result_published"] is False
    scored = replace(played, home_score=3, away_score=1)
    assert summaries._last_attributes(scored, None)["result_published"] is True


def test_season_replays_bara_denna_sasong():
    match = _match(match_id=10)
    current = _play("a", match.dt - timedelta(days=3), is_replay=True)
    old = _play("b", match.dt - timedelta(days=250), is_replay=True)
    assert summaries.season_replays([current, old], [match]) == [current]
    # Utan matcher behålls allt.
    assert summaries.season_replays([current, old], []) == [current, old]


def test_with_class_codes_lagger_till_arskull():
    match = _match(match_id=11, competition="Pantamera Pojkar 2013 A")
    labelled = summaries.with_class_codes(match)
    assert labelled.home_team == "Testlag A P2013"
    assert labelled.away_team == "Testlag B P2013"
    # Redan med årskull: oförändrat.
    assert summaries.with_class_codes(labelled) is labelled
    assert (
        summaries.calendar_entry(labelled).summary
        == "Testlag A P2013 – Testlag B P2013"
    )


def test_class_code():
    assert (
        summaries.class_code(_match(competition="Flickor 2010/2011 C")) == "F2010/2011"
    )
    assert summaries.class_code(_match(competition="Herrar Div 3")) == ""


@pytest.mark.parametrize("before", [MatchStatus.UNKNOWN, MatchStatus.PLANNED])
def test_status_events_slutsignal_nar_matchen_missats(before: MatchStatus) -> None:
    old = _match(match_id=20, status=before)
    new = replace(old, status=MatchStatus.FINISHED, home_score=4, away_score=2)
    events = summaries.status_events([old], [new])
    assert [e.type for e in events] == [EventType.MATCH_ENDED]
    assert events[0].score == "4 – 2"


def test_lineup_matches_bara_egna_inom_tva_dygn() -> None:
    own = _match(match_id=30, home_team_id=111111, dt=NOW + timedelta(hours=70))
    later = _match(match_id=31, away_team_id=111111, dt=NOW + timedelta(days=5))
    other = _match(match_id=32, home_team_id=5, dt=NOW + timedelta(hours=10))
    postponed = replace(own, match_id=33, postponed=True)
    found = summaries.lineup_matches([own, later, other, postponed], 111111, NOW)
    assert [m.match_id for m in found] == [30]
    assert summaries.lineup_matches([own], None, NOW) == []
    # Vakna när den senare matchen går in i fönstret (5 dygn - 3 dygn).
    wake = summaries.next_lineup_check([own, later], 111111, NOW)
    assert wake == timedelta(days=2).total_seconds()


def test_own_lineup_count_och_attribut() -> None:
    home = _match(match_id=34, home_team_id=111111)
    away = _match(match_id=35, away_team_id=111111)
    assert summaries.own_lineup_count(home, 111111, (3, 9)) == 3
    assert summaries.own_lineup_count(away, 111111, (3, 9)) == 9
    attrs = summaries.match_attributes(home, team_id=111111, lineup=0)
    assert attrs["lineup_players"] == 0
    assert attrs["lineup_registered"] is False
    assert "lineup_players" not in summaries.match_attributes(home, team_id=111111)


def test_started_lineup_matches() -> None:
    live = _match(match_id=36, home_team_id=111111, status=MatchStatus.IN_PROGRESS)
    paus = replace(live, match_id=37, status=MatchStatus.INTERMISSION)
    planned = replace(live, match_id=38, status=MatchStatus.PLANNED)
    other = replace(live, match_id=39, home_team_id=5)
    found = summaries.started_lineup_matches([live, paus, planned, other], 111111)
    assert [m.match_id for m in found] == [36, 37]


def test_next_lineup_check_hoppar_over_installda() -> None:
    later = _match(match_id=40, home_team_id=111111, dt=NOW + timedelta(days=5))
    assert (
        summaries.next_lineup_check([replace(later, postponed=True)], 111111, NOW)
        is None
    )
    assert (
        summaries.next_lineup_check([replace(later, cancelled=True)], 111111, NOW)
        is None
    )
