"""Fixtures för HA-tester. Alla API-anrop mockas – inget nätverk."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.innebandy.api import IbisApiClient
from custom_components.innebandy.const import MatchStatus
from custom_components.innebandy.models import (
    CareerRow,
    Match,
    MatchDetail,
    PlayerLicense,
    PlayerProfile,
    PlayerStats,
    SquadPlayer,
    Standings,
    StandingsRow,
    TeamInfo,
    TeamLeader,
)
from custom_components.innebandy.play import PlayClient

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Ladda custom_components i alla tester."""


_BASE_MATCH = Match(
    match_id=1,
    status=MatchStatus.PLANNED,
    dt=datetime.now(UTC) + timedelta(days=1),
    home_team="Testlag A",
    away_team="Testlag B",
    home_score=None,
    away_score=None,
    has_final=False,
    cancelled=False,
    postponed=False,
    time_missing=False,
    venue="Testhallen",
    competition="Testserien",
    season_id=44,
    broadcast_url=None,
    competition_id=900001,
)


TEST_PLAYER = PlayerProfile(
    player_id=444444,
    name="Spelare Test",
    club="Testklubb IF",
    matches=12,
    goals=5,
    assists=3,
    points=8,
    penalty_minutes=2,
    licenses=(
        PlayerLicense(44, "2026/27", "Testklubb IF", None, "Testlicens"),
        PlayerLicense(43, "2025/26", "Testklubb IF", None, "Testlicens"),
    ),
)


def make_match(**overrides: Any) -> Match:
    """Testmatch med påhittade värden; fält kan skrivas över."""
    return replace(_BASE_MATCH, **overrides)


@pytest.fixture
def mock_api() -> Generator[dict[str, AsyncMock]]:
    """Mocka alla publika metoder på IbisApiClient."""
    mocks = {
        "search_venues": AsyncMock(
            return_value=[{"ObjectID": 222222, "Name": "Testhallen"}]
        ),
        "search_teams": AsyncMock(
            return_value=[{"ObjectID": 111111, "Name": "Testlag A"}]
        ),
        "validate_venue": AsyncMock(return_value="Testhallen"),
        "validate_team": AsyncMock(return_value="Testlag A"),
        "get_current_season": AsyncMock(return_value=44),
        "get_venue_matches": AsyncMock(return_value=[make_match()]),
        "get_team_matches": AsyncMock(return_value=[make_match()]),
        "get_match_detail": AsyncMock(return_value=MatchDetail()),
        "get_lineup_counts": AsyncMock(return_value=(10, 10)),
        "get_competition_matches": AsyncMock(return_value=[]),
        "team_competitions": AsyncMock(return_value={900001: "Testserien"}),
        "team_info": AsyncMock(
            return_value=TeamInfo(
                competitions={900001: "Testserien"},
                players=(
                    SquadPlayer("Spelare Test", 7, "Center", True, 3, 4, 2, 6),
                    SquadPlayer("Spelare Två", 12, "Back", False, 3, 0, 1, 1),
                ),
                leaders=(TeamLeader("Ledare Test", "Huvudtränare"),),
            )
        ),
        "get_standings": AsyncMock(
            return_value=Standings(
                900001,
                "Testserien",
                (
                    StandingsRow(111111, "Testlag A", 1, 9, 3, 3, 0, 0, 12, 4, 8),
                    StandingsRow(222222, "Testlag B", 2, 0, 3, 0, 0, 3, 4, 12, -8),
                ),
            )
        ),
        "get_player_stats": AsyncMock(
            return_value={
                333333: PlayerStats(
                    333333, "Spelare Test", "Testlag A", 3, 4, 2, 6, 2, None
                )
            }
        ),
        "get_player": AsyncMock(return_value=TEST_PLAYER),
        "search_players": AsyncMock(
            return_value=[
                {
                    "ObjectID": 444444,
                    "Name": "Spelare Test",
                    "SecondaryObjectName": "Testklubb IF",
                    "ExtendedObjectInformation": {"LastActiveSeasonName": "2026/27"},
                }
            ]
        ),
        "get_player_career": AsyncMock(
            return_value=(
                CareerRow(
                    44,
                    "2026/27",
                    900001,
                    "Testserien",
                    111111,
                    "Testlag A",
                    5,
                    None,
                    None,
                    None,
                    None,
                    True,
                ),
            )
        ),
    }
    play_mocks = {
        "search_channels": AsyncMock(
            return_value=[{"name": "Testlag A P2014B", "slug": "testlag-a-p2014b"}]
        ),
        "games": AsyncMock(return_value=[]),
        "replays": AsyncMock(return_value=[]),
    }
    with (
        patch.multiple(IbisApiClient, **mocks),
        patch.multiple(PlayClient, **play_mocks),
    ):
        yield mocks | {f"play_{k}": v for k, v in play_mocks.items()}
