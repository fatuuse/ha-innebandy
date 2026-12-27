"""Tester för parse_match/parse_matches – ren parsing, ingen nätverksåtkomst."""

from __future__ import annotations

import pytest

from custom_components.innebandy.const import MatchStatus
from custom_components.innebandy.parsing import (
    parse_goal_events,
    parse_lineup_counts,
    parse_match,
    parse_match_detail,
    parse_matches,
    parse_play_games,
    parse_player,
    parse_player_career,
    parse_player_stats,
    parse_standings,
    parse_team_info,
)

RAW_MATCH = {
    "MatchID": 1703992,
    "MatchStatus": 1,
    "MatchDateTime": "2027-02-20T16:30:00",
    "HomeTeam": "Testlag A (B)",
    "AwayTeam": "Åkersberga IBF (B)",
    "GoalsHomeTeam": None,
    "GoalsAwayTeam": None,
    "HasFinalResult": False,
    "Cancelled": False,
    "Postponed": False,
    "MatchTimeMissing": False,
    "Venue": "Testhallen ",
    "CompetitionName": "Herrar Division 4 Norra",
    "SeasonID": 44,
    "BroadcastUrl": "",
}


def test_parse_match_basic_fields() -> None:
    match = parse_match(RAW_MATCH)
    assert match.match_id == 1703992
    assert match.status is MatchStatus.PLANNED
    assert match.home_team == "Testlag A (B)"
    assert match.venue == "Testhallen"  # trimmad
    assert match.broadcast_url is None  # tom sträng -> None
    assert match.score_str is None


def test_parse_match_handles_missing_datetime() -> None:
    raw = dict(RAW_MATCH, MatchDateTime="0001-01-01T00:00:00")
    assert parse_match(raw).dt is None


def test_parse_match_handles_empty_datetime() -> None:
    raw = dict(RAW_MATCH, MatchDateTime="")
    assert parse_match(raw).dt is None


def test_parse_match_handles_unknown_status() -> None:
    raw = dict(RAW_MATCH, MatchStatus=99)
    assert parse_match(raw).status is MatchStatus.UNKNOWN


def test_parse_match_with_live_score() -> None:
    raw = dict(RAW_MATCH, MatchStatus=3, GoalsHomeTeam=2, GoalsAwayTeam=1)
    match = parse_match(raw)
    assert match.is_live
    assert match.score_str == "2 – 1"


def test_parse_match_finished_is_not_upcoming() -> None:
    raw = dict(RAW_MATCH, MatchStatus=4, HasFinalResult=True)
    match = parse_match(raw)
    assert match.is_finished
    assert not match.is_upcoming


def test_parse_matches_ignores_non_list_input() -> None:
    assert parse_matches(None) == []
    assert parse_matches({"error": "not found"}) == []


def test_parse_matches_parses_each_item() -> None:
    result = parse_matches([RAW_MATCH, RAW_MATCH])
    assert len(result) == 2
    assert all(m.match_id == 1703992 for m in result)


# ------------------------------------------------------------ mål ur Events


def _event(event_id: int, minute: int, home: int, away: int, **extra: object) -> dict:
    return {
        "MatchEventID": event_id,
        "MatchID": 1,
        "Period": 1,
        "Minute": minute,
        "Second": 0,
        "GoalsHomeTeam": home,
        "GoalsAwayTeam": away,
        "MatchTeamName": "Testlag A",
        "IsHomeTeam": True,
        **extra,
    }


def test_parse_goal_events_kanner_igen_mal_pa_stallning():
    raw = {
        "Events": [
            _event(3, 10, 1, 1, PlayerName="Spelare B", PlayerID=2),
            _event(
                1,
                2,
                1,
                0,
                PlayerName="Spelare A",
                PlayerID=1,
                PlayerAssistName="Spelare C",
                PlayerAssistID=3,
            ),
            _event(2, 5, 1, 0, PlayerName="Spelare D", PenaltyCode="201"),
        ]
    }

    goals = parse_goal_events(raw)

    assert [g.event_id for g in goals] == [1, 3]
    assert goals[0].scorer_name == "Spelare A"
    assert goals[0].assist_name == "Spelare C"
    assert goals[0].assist_id == 3
    assert (goals[1].home_goals, goals[1].away_goals) == (1, 1)
    assert goals[1].assist_id is None


def test_parse_goal_events_tal_okand_form():
    assert parse_goal_events(None) == []
    assert parse_goal_events({"Events": None}) == []


# ------------------------------------------- matchdetalj, tabell, spelare


def test_parse_match_extra_falt():
    raw = dict(
        RAW_MATCH,
        HomeTeamID=111111,
        Referee1="Domare A",
        Referee2="",
        VenueLatitude=59.3,
        VenueLongitude=0,
        IntermediateResults=[
            {"Period": 2, "GoalsHomeTeam": 1, "GoalsAwayTeam": 0},
            {"Period": 1, "GoalsHomeTeam": 0, "GoalsAwayTeam": 2},
        ],
    )
    match = parse_match(raw)
    assert match.home_team_id == 111111
    assert match.referees == ("Domare A",)
    assert match.venue_latitude == 59.3
    assert match.venue_longitude is None
    assert match.period_scores == ((0, 2), (1, 0))


def test_parse_match_detail_mal_utvisning_och_skott():
    raw = {
        "Events": [
            _event(1, 2, 1, 0, MatchEventTypeID=1, PlayerName="Spelare A"),
            _event(
                2,
                4,
                1,
                0,
                MatchEventTypeID=7,
                PlayerName="Spelare B",
                PenaltyName="Slag",
                PenaltyCode="201",
            ),
        ],
        "ShotsOnGoal": [
            {"Period": 1, "ShotsHomeTeam": 5, "ShotsAwayTeam": 2},
            {"Period": 2, "ShotsHomeTeam": 3, "ShotsAwayTeam": 4},
        ],
    }
    detail = parse_match_detail(raw)

    assert [g.scorer_name for g in detail.goals] == ["Spelare A"]
    assert [p.penalty for p in detail.penalties] == ["Slag"]
    assert (detail.shots_home, detail.shots_away) == (8, 6)


def test_parse_standings_summerar_hemma_och_borta():
    raw = {
        "StandingsRows": [
            {
                "TeamID": 2,
                "TeamName": "Testlag B",
                "Position": 2,
                "Points": 3,
                "PlayedMatchesHome": 1,
                "PlayedMatchesAway": 1,
                "WinsHome": 1,
                "LossesAway": 1,
                "GoalsScoredHome": 3,
                "GoalsScoredAway": 1,
                "GoalsAgainstHome": 1,
                "GoalsAgainstAway": 4,
            },
            {"TeamID": 1, "TeamName": "Testlag A", "Position": 1, "Points": 6},
        ]
    }
    table = parse_standings(raw, 900001, "Testserien")
    assert [r.team_id for r in table.rows] == [1, 2]
    row = table.rows[1]
    assert (row.played, row.wins, row.losses) == (2, 1, 1)
    assert (row.goals_for, row.goals_against, row.goal_diff) == (4, 5, -1)


def test_parse_player_stats_summerar_tavlingar():
    raws = [
        {
            "PlayerStatisticsRows": [
                {
                    "PlayerID": 333333,
                    "PlayerName": "Spelare Test",
                    "GoalsScored": 2,
                    "Assists": 1,
                    "Points": 3,
                    "MatchesPlayed": 2,
                },
                {"PlayerID": 999999, "PlayerName": "Annan", "Points": 9},
            ]
        },
        {
            "PlayerStatisticsRows": [
                {"PlayerID": 333333, "GoalsScored": 1, "Points": 1, "MatchesPlayed": 1},
            ]
        },
        None,
    ]
    stats = parse_player_stats(raws, {333333})
    assert list(stats) == [333333]
    assert stats[333333].goals == 3
    assert stats[333333].points == 4
    assert stats[333333].matches == 3
    assert stats[333333].name == "Spelare Test"


def test_parse_standings_tal_lista_av_rader_och_grupper():
    row_a = {"TeamID": 1, "TeamName": "Testlag A", "Position": 1, "Points": 6}
    row_b = {"TeamID": 2, "TeamName": "Testlag B", "Position": 2, "Points": 3}

    as_rows = parse_standings([row_a, row_b], 1, "Serie")
    as_groups = parse_standings(
        [{"StandingsRows": [row_a]}, {"StandingsRows": [row_b]}], 1, "Serie"
    )
    nested = parse_standings({"Standings": [{"StandingsRows": [row_a, row_b]}]}, 1, "S")

    for table in (as_rows, as_groups, nested):
        assert [r.team_id for r in table.rows] == [1, 2]
    assert parse_standings({"x": 1}, 1, "S").rows == ()


def test_parse_match_tar_bort_mellanslag_i_lagnamn():
    match = parse_match(dict(RAW_MATCH, HomeTeam="Testlag A ", AwayTeam=" Testlag B "))
    assert (match.home_team, match.away_team) == ("Testlag A", "Testlag B")


def test_parse_team_info_utan_kansliga_falt():
    raw = {
        "Competitions": [{"CompetitionID": 900001, "Name": "Testserien "}],
        "Players": [
            {
                "Name": "Spelare Två",
                "ShirtNo": 12,
                "Age": 11,
                "BirthYear": 2015,
                "PersonID": 5,
                "ImageUrl": "x.png",
                "Goals": 1,
            },
            {"Name": "Spelare Test", "ShirtNo": 7, "Captain": True, "Position": "C"},
            {"Name": "Utan nummer"},
        ],
        "TeamPersons": [
            {
                "Name": "Ledare Test",
                "RoleName": "Tränare",
                "PersonalIdentityNumber": "PNR-TEST",
                "MobilePhone": "TEL-TEST",
                "Email": "x@example.invalid",
            },
        ],
    }

    info = parse_team_info(raw)

    assert info.competitions == {900001: "Testserien"}
    assert [p.name for p in info.players] == [
        "Spelare Test",
        "Spelare Två",
        "Utan nummer",
    ]
    assert info.players[0].captain
    assert [(lead.name, lead.role) for lead in info.leaders] == [
        ("Ledare Test", "Tränare")
    ]
    text = repr(info)
    for secret in ("2015", "PNR-TEST", "TEL-TEST", "example.invalid", "x.png"):
        assert secret not in text


def test_mal_utan_lagnamn_far_lag_fran_stallningen():
    raw = {
        "HomeTeamID": 1,
        "AwayTeamID": 2,
        "Events": [
            {
                "MatchEventID": 1,
                "Period": 1,
                "Minute": 2,
                "GoalsHomeTeam": 0,
                "GoalsAwayTeam": 1,
                "PlayerName": "Spelare B",
            },
            {
                "MatchEventID": 2,
                "Period": 1,
                "Minute": 5,
                "GoalsHomeTeam": 1,
                "GoalsAwayTeam": 1,
                "PlayerName": "Spelare A",
            },
            {
                "MatchEventID": 3,
                "Period": 1,
                "Minute": 7,
                "PenaltyCode": "201",
                "PlayerName": "Spelare C",
                "MatchTeamID": 1,
            },
        ],
    }

    detail = parse_match_detail(raw)

    assert [(g.scorer_name, g.team_name, g.is_home_team) for g in detail.goals] == [
        ("Spelare B", "", False),
        ("Spelare A", "", True),
    ]
    assert detail.penalties[0].is_home_team is True


PLAYER_RAW = {
    "PlayerID": 444444,
    "PersonID": 555555,
    "TeamID": 0,
    "Name": "Spelare Test ",
    "Age": 11,
    "BirthYear": 2015,
    "ShirtNo": None,
    "Position": "",
    "Captain": False,
    "ImageUrl": None,
    "Matches": 12,
    "Goals": 5,
    "Assists": 3,
    "Points": 8,
    "PenaltyMinutes": 2,
    "LicensedAssociationName": "Testklubb IF",
    "LicenseHistory": [
        {
            "SeasonID": 43,
            "SeasonName": "2025/26",
            "AssociationName": "Testklubb IF",
            "AssociationLogotypeUrl": "https://example.invalid/logo.png",
            "LicenseTypeName": "Testlicens A",
        },
        {
            "SeasonID": 44,
            "SeasonName": "2026/27",
            "AssociationName": "Testklubb IF",
            "AssociationLogotypeUrl": "https://example.invalid/logo.png",
            "LicenseTypeName": "Testlicens B",
        },
    ],
}


def test_parse_player():
    player = parse_player(PLAYER_RAW)
    assert player is not None
    assert player.player_id == 444444
    assert player.name == "Spelare Test"
    assert player.club == "Testklubb IF"
    assert (player.matches, player.goals, player.assists, player.points) == (
        12,
        5,
        3,
        8,
    )
    assert player.penalty_minutes == 2
    assert player.number is None
    # Senaste säsongen först.
    assert [lic.season for lic in player.licenses] == ["2026/27", "2025/26"]
    assert player.current_license is not None
    assert player.current_license.license_type == "Testlicens B"
    # Ålder, födelseår och person-ID sparas inte.
    fields = set(player.__dataclass_fields__)
    assert not fields & {"age", "birth_year", "person_id"}


def test_parse_player_ogiltig():
    assert parse_player(None) is None
    assert parse_player({"PlayerID": 0}) is None


def _career_row(season_id: int, competition_id: int, **kw: object) -> dict[str, object]:
    row: dict[str, object] = {
        "PlayerID": 444444,
        "SeasonID": season_id,
        "Season": f"20{season_id - 18}/{season_id - 17}",
        "CompetitionID": competition_id,
        "Competition": f"Testserien {competition_id} ",
        "TeamID": 111111,
        "Team": "Testlag A ",
        "Matches": 3,
        "Goals": None,
        "Assists": None,
        "Points": None,
        "PenaltyMinutes": None,
        "CurrentSeason": season_id == 44,
    }
    row.update(kw)
    return row


def test_parse_player_career():
    raw = {
        "PlayerCareerRows": [
            _career_row(43, 900003),
            _career_row(44, 900002, Goals=2, Points=3, Assists=1),
            _career_row(44, 900001),
        ]
    }
    rows = parse_player_career(raw)
    assert [(r.season_id, r.competition_id) for r in rows] == [
        (44, 900001),
        (44, 900002),
        (43, 900003),
    ]
    assert rows[0].competition == "Testserien 900001"
    assert rows[0].team == "Testlag A"
    assert rows[0].goals is None
    assert rows[1].goals == 2
    assert rows[0].current
    assert not rows[2].current
    assert parse_player_career(None) == ()
    assert parse_player_career({"PlayerCareerRows": None}) == ()


def test_parse_matches_hoppar_over_trasiga_poster(caplog):
    good = dict(RAW_MATCH)
    matches = parse_matches([good, "inte en match", {"MatchID": None}, None])
    assert [m.match_id for m in matches] == [good["MatchID"]]

    with caplog.at_level("WARNING"):
        assert parse_matches([{"Foo": 1}, 3]) == []
    assert any("Inga av 2 matcher" in r.message for r in caplog.records)


def _play_item(ident: str, **kw: object) -> dict[str, object]:
    item: dict[str, object] = {
        "type": "game",
        "ident": ident,
        "title": "Testlag A - Testlag B",
        "start_at": 1797763200,
        "is_live_and_started": False,
        "has_livestream": True,
        "is_replay": False,
        "highlight_slug": None,
        "duration": None,
        "display_company": {"subdomain": "testlag-a"},
    }
    item.update(kw)
    return item


def test_parse_play_games():
    games = parse_play_games(
        [
            _play_item("abc123", highlight_slug="testlag-a-testlag-b-1", duration=3711),
            _play_item("live1", is_live_and_started=True),
            {"type": "video", "ident": "x"},
            _play_item("", title="utan ident"),
            "skräp",
        ]
    )
    assert [g.ident for g in games] == ["abc123", "live1"]
    first = games[0]
    assert first.url == "https://play.innebandy.se/testlag-a/games/g/abc123"
    assert (
        first.highlight_url
        == "https://play.innebandy.se/testlag-a/watch/testlag-a-testlag-b-1"
    )
    assert first.start is not None and first.start.tzinfo is not None
    assert first.duration == 3711
    assert games[1].is_live and games[1].highlight_url is None
    assert parse_play_games(None) == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (4, 4),
        (0, 0),
        ("4", 4),
        (" 12 ", 12),
        (3.0, 3),
        (None, None),
        ("", None),
        ("4-2", None),
        (2.5, None),
        (-1, None),
        (True, None),
        ([4], None),
    ],
)
def test_parse_match_validerar_mal(raw: object, expected: int | None) -> None:
    match = parse_match(dict(RAW_MATCH, GoalsHomeTeam=raw, GoalsAwayTeam=raw))
    assert match.home_score == expected
    assert match.away_score == expected


def test_parse_lineup_counts() -> None:
    raw = {
        "HomeTeam": "Testlag A",
        "AwayTeam": "Testlag B",
        "HomeTeamPlayers": None,
        "AwayTeamPlayers": [{"Name": "Spelare Test"}, {"Name": "Spelare Två"}],
    }
    assert parse_lineup_counts(raw) == (0, 2)
    assert parse_lineup_counts(None) == (0, 0)
