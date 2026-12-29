"""Plattformar, delad klient, schemaläggning och omladdning."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from custom_components.innebandy.const import (
    CONF_LIVE_INTERVAL,
    CONF_OBJECT_ID,
    CONF_OBJECT_NAME,
    CONF_TYPE,
    DOMAIN,
    EVENT_MATCH_EVENT,
    MatchStatus,
)
from custom_components.innebandy.exceptions import (
    PERMANENT_RETRY_INTERVAL,
    TRANSIENT_RETRY_INTERVAL,
    IbisApiError,
    IbisConnectionError,
)
from custom_components.innebandy.shared import DATA_SHARED

from .conftest import make_match


def _venue_entry(hass: HomeAssistant, venue_id: int = 222222) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"venue_{venue_id}",
        title="Testhallen",
        data={
            CONF_TYPE: "venue",
            CONF_OBJECT_ID: venue_id,
            CONF_OBJECT_NAME: "Testhallen",
        },
    )
    entry.add_to_hass(hass)
    return entry


def _team_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="team_111111",
        title="Testlag A P2014B",
        data={
            CONF_TYPE: "team",
            CONF_OBJECT_ID: 111111,
            CONF_OBJECT_NAME: "Testlag A P2014B",
        },
    )
    entry.add_to_hass(hass)
    return entry


async def test_delad_klient_mellan_poster(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    venue = _venue_entry(hass)
    team = _team_entry(hass)

    # Första async_setup startar integrationen, och HA laddar då alla poster.
    assert await hass.config_entries.async_setup(venue.entry_id)
    await hass.async_block_till_done()
    assert venue.state is ConfigEntryState.LOADED
    assert team.state is ConfigEntryState.LOADED

    assert venue.runtime_data.coordinator.client is team.runtime_data.coordinator.client
    assert hass.data[DATA_SHARED].entry_ids == {venue.entry_id, team.entry_id}

    assert await hass.config_entries.async_unload(venue.entry_id)
    assert hass.data[DATA_SHARED].entry_ids == {team.entry_id}

    assert await hass.config_entries.async_unload(team.entry_id)
    assert DATA_SHARED not in hass.data


async def test_omladdning_stanger_inte_delad_session(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    """Omladdning av posten som skapade sessionen får inte stänga den."""
    venue = _venue_entry(hass)
    team = _team_entry(hass)
    assert await hass.config_entries.async_setup(venue.entry_id)
    await hass.async_block_till_done()
    session = hass.data[DATA_SHARED].session

    assert await hass.config_entries.async_reload(venue.entry_id)
    await hass.async_block_till_done()
    assert venue.state is ConfigEntryState.LOADED
    assert not session.closed
    assert hass.data[DATA_SHARED].session is session
    assert venue.runtime_data.coordinator.client is team.runtime_data.coordinator.client

    assert await hass.config_entries.async_unload(venue.entry_id)
    assert await hass.config_entries.async_unload(team.entry_id)
    assert session.closed


async def test_kalender_handelser(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    start = dt_util.utcnow() + timedelta(days=1)
    mock_api["get_team_matches"].return_value = [
        make_match(
            dt=start,
            home_team="Testlag A",
            home_team_id=111111,
            away_team="Testlag B",
            away_team_id=222222,
            venue="Testhallen",
            competition="Testserien",
        ),
        make_match(match_id=2, dt=start + timedelta(days=1), cancelled=True),
    ]
    entry = _team_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    response = await hass.services.async_call(
        "calendar",
        "get_events",
        {
            "entity_id": "calendar.testlag_a_p2014b_calendar",
            "start_date_time": dt_util.utcnow(),
            "end_date_time": dt_util.utcnow() + timedelta(days=7),
        },
        blocking=True,
        return_response=True,
    )

    events = response["calendar.testlag_a_p2014b_calendar"]["events"]
    assert [e["summary"] for e in events] == ["Testlag A P2014B – Testlag B"]
    assert events[0]["location"] == "Testhallen"
    assert events[0]["description"].startswith(
        "Testserien\nhttps://stats.innebandy.se/"
    )


async def test_nasta_match_sensor_och_attribut(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    start = (dt_util.utcnow() + timedelta(days=2)).replace(microsecond=0)
    mock_api["get_venue_matches"].return_value = [
        make_match(dt=start, broadcast_url="https://example.invalid/tv")
    ]
    entry = _venue_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.testhallen_next_match")
    assert state is not None
    assert dt_util.parse_datetime(state.state) == start
    assert state.attributes["device_class"] == "timestamp"
    assert state.attributes["broadcast_url"] == "https://example.invalid/tv"
    assert state.attributes["home_team"] == "Testlag A"
    assert state.attributes["url"].startswith("https://stats.innebandy.se/sasong/")


async def test_hall_uppdateras_en_gang_per_dygn(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    mock_api["get_venue_matches"].return_value = []
    entry = _venue_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator
    assert coordinator.update_interval == timedelta(hours=24)


async def test_live_intervall_fran_alternativ(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    mock_api["get_team_matches"].return_value = [
        make_match(
            status=MatchStatus.IN_PROGRESS,
            home_score=0,
            away_score=0,
            home_team_id=111111,
        )
    ]
    entry = _team_entry(hass)
    hass.config_entries.async_update_entry(entry, options={CONF_LIVE_INTERVAL: 30})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.runtime_data.coordinator.update_interval == timedelta(seconds=30)
    assert hass.states.get("sensor.testlag_a_p2014b_live_match").state == "0 – 0"


async def test_hall_snabbpollar_inte_under_match(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    mock_api["get_venue_matches"].return_value = [
        make_match(status=MatchStatus.IN_PROGRESS, home_score=0, away_score=0)
    ]
    entry = _venue_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.runtime_data.coordinator.update_interval == timedelta(hours=24)


async def test_andrade_alternativ_laddar_om(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    entry = _team_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    first = entry.runtime_data.coordinator

    hass.config_entries.async_update_entry(entry, options={CONF_LIVE_INTERVAL: 60})
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.coordinator is not first
    assert entry.runtime_data.coordinator.live_interval == 60


async def test_slutsignal_skickas_en_gang_for_lag_och_hall(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    live = make_match(
        status=MatchStatus.IN_PROGRESS,
        home_score=1,
        away_score=0,
        home_team_id=111111,
    )
    mock_api["get_venue_matches"].return_value = [live]
    mock_api["get_team_matches"].return_value = [live]
    venue = _venue_entry(hass)
    team = _team_entry(hass)
    events = async_capture_events(hass, EVENT_MATCH_EVENT)
    assert await hass.config_entries.async_setup(venue.entry_id)
    await hass.async_block_till_done()

    ended = replace(live, status=MatchStatus.FINISHED)
    mock_api["get_venue_matches"].return_value = [ended]
    mock_api["get_team_matches"].return_value = [ended]
    mock_api["get_competition_matches"].return_value = [ended]
    # Hallen upptäcker slutsignalen först, men laget har företräde.
    await venue.runtime_data.coordinator.async_refresh()
    await team.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()

    assert [e.data["type"] for e in events] == ["match_ended"]
    assert events[0].data["object_type"] == "team"
    assert events[0].data["entry_id"] == team.entry_id
    assert events[0].data["url"] == (
        f"https://stats.innebandy.se/sasong/44/serie/900001/match/{live.match_id}"
    )


async def test_spelare_ger_bara_sensorer(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Spelare Test",
        unique_id="player_444444",
        data={
            CONF_TYPE: "player",
            CONF_OBJECT_ID: 444444,
            CONF_OBJECT_NAME: "Spelare Test",
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    states = hass.states.async_all()
    assert {s.domain for s in states} == {"button", "sensor"}
    points = hass.states.get("sensor.spelare_test_points")
    assert points is not None
    assert points.state == "8"
    assert points.attributes["goals"] == 5
    club = hass.states.get("sensor.spelare_test_club")
    assert club is not None
    assert club.state == "Testklubb IF"
    assert club.attributes["seasons"] == ["2026/27", "2025/26"]
    season = hass.states.get("sensor.spelare_test_matches_this_season")
    assert season is not None
    assert season.state == "5"
    assert season.attributes["season"] == "2026/27"
    assert season.attributes["teams"] == ["Testlag A"]
    assert entry.runtime_data.coordinator.update_interval == timedelta(hours=24)
    mock_api["get_venue_matches"].assert_not_awaited()

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_ny_sasong_tas_upp_utan_omstart(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    entry = _team_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data.coordinator
    assert coordinator.season_id == 44

    # Månadskontrollen är inte förfallen: säsongen hämtas inte igen.
    mock_api["get_current_season"].reset_mock()
    await coordinator.async_refresh()
    mock_api["get_current_season"].assert_not_awaited()

    # En tabellsensor från förra säsongen som inte finns i den nya.
    registry = er.async_get(hass)
    old = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{entry.entry_id}_standings_999999",
        config_entry=entry,
    )

    mock_api["get_current_season"].return_value = 45
    coordinator._season_due_at = 0.0
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.season_id == 45
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, entry.entry_id)})
    assert device is not None
    assert device.configuration_url is not None
    assert "/sasong/45/" in device.configuration_url
    assert registry.async_get(old.entity_id) is None


async def test_innebandy_play_sensor_och_lankar(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    from custom_components.innebandy.models import PlayGame

    start = (dt_util.utcnow() + timedelta(days=2)).replace(microsecond=0)
    mock_api["get_competition_matches"].return_value = [make_match(dt=start)]
    mock_api["get_team_matches"].return_value = [make_match(dt=start)]
    game = PlayGame(
        ident="abc123",
        title="Testlag A - Testlag B",
        start=start,
        url="https://play.innebandy.se/testlag-a-p2014b/games/g/abc123",
        has_livestream=True,
    )
    replay = PlayGame(
        ident="old1",
        title="Testlag A - Testlag C",
        start=start - timedelta(days=7),
        url="https://play.innebandy.se/testlag-a-p2014b/games/g/old1",
        is_replay=True,
        highlight_url="https://play.innebandy.se/testlag-a-p2014b/watch/h1",
    )
    mock_api["play_games"].return_value = [game]
    mock_api["play_replays"].return_value = [replay]
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="team_111111",
        title="Testlag A P2014B",
        data={
            CONF_TYPE: "team",
            CONF_OBJECT_ID: 111111,
            CONF_OBJECT_NAME: "Testlag A P2014B",
        },
        options={"play": True, "play_channel": "testlag-a-p2014b"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    play = hass.states.get("sensor.testlag_a_p2014b_innebandy_play")
    assert play is not None
    assert play.state == "Testlag A - Testlag C"
    assert play.attributes["highlight_url"] == replay.highlight_url
    mock_api["play_games"].assert_awaited_with("testlag-a-p2014b")


async def test_knappen_uppdatera(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    entry = _team_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    calls = mock_api["get_standings"].await_count
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": "button.testlag_a_p2014b_refresh"},
        blocking=True,
    )
    await hass.async_block_till_done()
    # Knappen hämtar även tabellen, utan att vänta på nästa schemalagda tillfälle.
    assert mock_api["get_standings"].await_count > calls


async def test_hall_har_ingen_truppsensor(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    venue = _venue_entry(hass)
    # En truppsensor från en äldre version tas bort vid start.
    registry = er.async_get(hass)
    old = registry.async_get_or_create(
        "sensor", DOMAIN, f"{venue.entry_id}_squad", config_entry=venue
    )
    assert await hass.config_entries.async_setup(venue.entry_id)
    await hass.async_block_till_done()

    assert registry.async_get(old.entity_id) is None
    assert not [
        e
        for e in er.async_entries_for_config_entry(registry, venue.entry_id)
        if e.unique_id.endswith("_squad")
    ]


async def test_upprepade_handshakefel_ger_reparation(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    venue = _venue_entry(hass)
    assert await hass.config_entries.async_setup(venue.entry_id)
    await hass.async_block_till_done()
    coordinator = venue.runtime_data.coordinator
    auth = hass.data[DATA_SHARED].client.auth
    issues = ir.async_get(hass)

    auth.handshake_failures = 3
    await coordinator.async_refresh()
    assert issues.async_get_issue(DOMAIN, "handshake_failed") is not None

    auth.handshake_failures = 0
    await coordinator.async_refresh()
    assert issues.async_get_issue(DOMAIN, "handshake_failed") is None


async def test_paminnelse_nar_laguppstallning_saknas(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    match = make_match(home_team_id=111111, away_team_id=999999)
    mock_api["get_team_matches"].return_value = [match]
    mock_api["get_lineup_counts"].return_value = (0, 12)
    team = _team_entry(hass)
    events = async_capture_events(hass, EVENT_MATCH_EVENT)
    assert await hass.config_entries.async_setup(team.entry_id)
    await hass.async_block_till_done()
    coordinator = team.runtime_data.coordinator
    assert coordinator.data.next_attributes["lineup_registered"] is False
    assert events == []  # inte vid första uppdateringen

    # Nästa kontroll (efter LINEUP_RECHECK) skickar påminnelsen, en gång.
    coordinator._lineup_checked.clear()
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    coordinator._lineup_checked.clear()
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert [e.data["type"] for e in events] == ["lineup_missing"]
    # Länk till matchen (för knappen i notisen) och vilket lag det gäller.
    assert events[0].data["url"]
    assert events[0].data["team"] == team.data[CONF_OBJECT_NAME]

    # Spelare inlagda: attributet uppdateras och inga fler anrop görs.
    mock_api["get_lineup_counts"].return_value = (11, 12)
    coordinator._lineup_checked.clear()
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.data.next_attributes["lineup_players"] == 11
    calls = mock_api["get_lineup_counts"].await_count
    await coordinator.async_refresh()
    assert mock_api["get_lineup_counts"].await_count == calls


async def test_laguppstallning_hamtas_en_gang_vid_start(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    match = make_match(
        home_team_id=111111, away_team_id=999999, status=MatchStatus.IN_PROGRESS
    )
    mock_api["get_team_matches"].return_value = [match]
    mock_api["get_lineup_counts"].return_value = (14, 12)
    team = _team_entry(hass)
    assert await hass.config_entries.async_setup(team.entry_id)
    await hass.async_block_till_done()
    coordinator = team.runtime_data.coordinator
    assert coordinator.data.live_attributes["lineup_players"] == 14

    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert mock_api["get_lineup_counts"].await_count == 1


async def test_avbruten_uppdatering_raknas_inte_som_fel(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    """Ett avbrott (t.ex. omladdning) under hämtningen ska avbryta
    uppdateringen, inte behandlas som ett API-fel."""
    live = make_match(
        home_team_id=111111, status=MatchStatus.IN_PROGRESS, home_score=0, away_score=0
    )
    mock_api["get_team_matches"].return_value = [live]
    team = _team_entry(hass)
    assert await hass.config_entries.async_setup(team.entry_id)
    await hass.async_block_till_done()
    coordinator = team.runtime_data.coordinator

    # Avbrottet kommer mitt i hämtningen (snabbpollning eller full hämtning).
    # Att avbrott från gather(..., return_exceptions=True) släpps igenom
    # testas i tests/test_exceptions.py.
    # Integrationens egen uppdatering anropas direkt: HA:s async_refresh()
    # hanterar själv avbrott, så det vi testar är att _async_update_data
    # släpper igenom CancelledError i stället för att göra UpdateFailed av det.
    mock_api["get_team_matches"].side_effect = asyncio.CancelledError
    mock_api["get_competition_matches"].side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await coordinator._async_update_data()
    assert coordinator.last_update_success

    mock_api["get_team_matches"].side_effect = None
    mock_api["get_competition_matches"].side_effect = None
    mock_api["get_competition_matches"].return_value = [live]
    await coordinator.async_refresh()
    assert coordinator.last_update_success


async def test_natverket_forsvinner_mitt_under_match(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    live = make_match(
        home_team_id=111111, status=MatchStatus.IN_PROGRESS, home_score=2, away_score=1
    )
    mock_api["get_team_matches"].return_value = [live]
    team = _team_entry(hass)
    assert await hass.config_entries.async_setup(team.entry_id)
    await hass.async_block_till_done()
    coordinator = team.runtime_data.coordinator
    live_interval = coordinator.update_interval

    # Under match hämtas bara tävlingens matcher (snabbpolling).
    mock_api["get_team_matches"].side_effect = IbisConnectionError("nere")
    mock_api["get_competition_matches"].side_effect = IbisConnectionError("nere")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert not coordinator.last_update_success
    # Försöker igen i samma takt som under match, och senaste data finns kvar.
    assert coordinator.update_interval == live_interval
    assert coordinator.data.live_match is not None

    mock_api["get_team_matches"].side_effect = None
    mock_api["get_competition_matches"].side_effect = None
    mock_api["get_team_matches"].return_value = [replace(live, home_score=3)]
    mock_api["get_competition_matches"].return_value = [replace(live, home_score=3)]
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert coordinator.data.live_match.home_score == 3


async def test_tillfalligt_fel_forsoker_snart_permanent_vantar(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    venue = _venue_entry(hass)
    assert await hass.config_entries.async_setup(venue.entry_id)
    await hass.async_block_till_done()
    coordinator = venue.runtime_data.coordinator
    assert coordinator.update_interval == timedelta(days=1)

    mock_api["get_venue_matches"].side_effect = IbisApiError(429, "för många")
    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(seconds=TRANSIENT_RETRY_INTERVAL)
    assert coordinator.last_exception.translation_key == "api_unavailable"

    mock_api["get_venue_matches"].side_effect = IbisApiError(403, "nej")
    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(seconds=PERMANENT_RETRY_INTERVAL)
    assert coordinator.last_exception.translation_key == "api_error"

    mock_api["get_venue_matches"].side_effect = None
    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(days=1)


async def test_felaktig_hall_paverkar_inte_lag(
    hass: HomeAssistant, mock_api: dict[str, AsyncMock]
) -> None:
    mock_api["get_venue_matches"].side_effect = IbisApiError(404, "saknas")
    venue = _venue_entry(hass)
    team = _team_entry(hass)
    assert await hass.config_entries.async_setup(team.entry_id)
    await hass.async_block_till_done()

    assert team.state is ConfigEntryState.LOADED
    assert venue.state is ConfigEntryState.SETUP_RETRY
    assert team.runtime_data.coordinator.last_update_success
    assert hass.states.get("sensor.testlag_a_p2014b_next_match") is not None
    # Den delade klienten lever kvar för laget.
    assert hass.data[DATA_SHARED].entry_ids == {team.entry_id}
