"""Sensorer: matcher, senaste resultat, tabell och spelare.

Läser enbart förberäknad data från coordinatorn (IbisData).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, Outcome
from .coordinator import IbisCoordinator
from .entity import IbisEntity, PlayerEntity
from .models import AttrValue, IbisData, PlayerData
from .player_coordinator import PlayerCoordinator
from .runtime import InnebandyConfigEntry

PARALLEL_UPDATES: Final = 0


@dataclass(frozen=True, kw_only=True)
class IbisSensorEntityDescription(SensorEntityDescription):
    """Värde, attribut och bild – alla läses ur IbisData."""

    value_fn: Callable[[IbisData], datetime | str | int | None]
    attributes_fn: Callable[[IbisData], dict[str, AttrValue]]
    picture_fn: Callable[[IbisData], str | None] = lambda _: None
    team_only: bool = False


SENSORS: Final[tuple[IbisSensorEntityDescription, ...]] = (
    IbisSensorEntityDescription(
        key="next_match",
        translation_key="nasta_match",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda d: d.next_match.dt if d.next_match else None,
        attributes_fn=lambda d: d.next_attributes,
        picture_fn=lambda d: d.next_picture,
    ),
    IbisSensorEntityDescription(
        key="live_match",
        translation_key="live_match",
        value_fn=lambda d: d.live_value,
        attributes_fn=lambda d: d.live_attributes,
        picture_fn=lambda d: d.live_picture,
    ),
    IbisSensorEntityDescription(
        key="last_result",
        translation_key="last_result",
        value_fn=lambda d: d.last_value,
        attributes_fn=lambda d: d.last_attributes,
        picture_fn=lambda d: d.last_picture,
    ),
    IbisSensorEntityDescription(
        key="squad",
        translation_key="squad",
        team_only=True,
        value_fn=lambda d: d.squad_count,
        attributes_fn=lambda d: d.squad_attributes,
        picture_fn=lambda d: d.team_logo,
    ),
    IbisSensorEntityDescription(
        key="play",
        translation_key="play",
        value_fn=lambda d: d.play_value,
        attributes_fn=lambda d: d.play_attributes,
        team_only=True,
    ),
    IbisSensorEntityDescription(
        key="last_outcome",
        translation_key="last_outcome",
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.ENUM,
        options=[str(o) for o in Outcome],
        value_fn=lambda d: str(d.last_outcome) if d.last_outcome else None,
        attributes_fn=lambda d: {},
        team_only=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: InnebandyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Tabellsensorer läggs till för varje tävling laget deltar i, även
    tävlingar som tillkommer under säsongen. Spelarsensorer skapas för
    spelarna i alternativen."""
    coordinator = entry.runtime_data.coordinator
    if isinstance(coordinator, PlayerCoordinator):
        async_add_entities(
            PlayerProfileSensor(coordinator, desc) for desc in PLAYER_SENSORS
        )
        return
    is_team = coordinator.team_id is not None
    wanted = [
        desc
        for desc in SENSORS
        if (is_team or not desc.team_only)
        and (desc.key != "play" or coordinator.play_channel)
    ]
    _remove_unused(hass, entry, {d.key for d in SENSORS} - {d.key for d in wanted})
    entities: list[SensorEntity] = [IbisSensor(coordinator, desc) for desc in wanted]
    entities += [
        IbisPlayerSensor(coordinator, pid, _player_name(coordinator.data, pid))
        for pid in sorted(coordinator.player_ids)
    ]
    async_add_entities(entities)

    known: set[int] = set()

    @callback
    def _add_new_standings() -> None:
        """Lägg till tabellsensorer för tävlingar som dykt upp sedan sist."""
        new = {
            cid: table.competition
            for cid, table in coordinator.data.standings.items()
            if cid not in known
        }
        if new:
            known.update(new)
            async_add_entities(
                IbisStandingsSensor(coordinator, cid, name) for cid, name in new.items()
            )

    _add_new_standings()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_standings))


def _player_name(data: IbisData, player_id: int) -> str:
    stats = data.players.get(player_id)
    return stats.name if stats and stats.name else str(player_id)


class IbisSensor(IbisEntity, SensorEntity):
    """Sensor som läser ett värde ur coordinator.data."""

    entity_description: IbisSensorEntityDescription
    # Trupplistor ändras sällan och kan vara stora: sparas inte i historiken.
    _unrecorded_attributes = frozenset({"players", "leaders", "replays"})

    def __init__(
        self, coordinator: IbisCoordinator, description: IbisSensorEntityDescription
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> datetime | str | int | None:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, AttrValue]:
        return self.entity_description.attributes_fn(self.coordinator.data)

    @property
    def entity_picture(self) -> str | None:
        return self.entity_description.picture_fn(self.coordinator.data)


STANDINGS_DESCRIPTION: Final = SensorEntityDescription(
    key="standings", translation_key="standings"
)
# Mål, poäng och matcher räknas bara uppåt och nollställs vid ny säsong:
# TOTAL_INCREASING ger rätt långtidsstatistik (en minskning räknas som nollställning).
PLAYER_DESCRIPTION: Final = SensorEntityDescription(
    key="player",
    translation_key="player",
    state_class=SensorStateClass.TOTAL_INCREASING,
)


class IbisStandingsSensor(IbisEntity, SensorEntity):
    """Lagets placering i en tävling. Hela tabellen som attribut."""

    entity_description = STANDINGS_DESCRIPTION
    _unrecorded_attributes = frozenset({"table"})

    def __init__(
        self, coordinator: IbisCoordinator, competition_id: int, competition: str
    ) -> None:
        super().__init__(coordinator, f"standings_{competition_id}")
        self._competition_id = competition_id
        self._attr_translation_placeholders = {"competition": competition}

    @property
    def native_value(self) -> int | None:
        return self.coordinator.data.standings_values.get(self._competition_id)

    @property
    def extra_state_attributes(self) -> dict[str, AttrValue]:
        return self.coordinator.data.standings_attributes.get(self._competition_id, {})


class IbisPlayerSensor(IbisEntity, SensorEntity):
    """Poäng för en spelare under säsongen, mål och assist som attribut."""

    entity_description = PLAYER_DESCRIPTION

    def __init__(self, coordinator: IbisCoordinator, player_id: int, name: str) -> None:
        super().__init__(coordinator, f"player_{player_id}")
        self._player_id = player_id
        self._attr_translation_placeholders = {"player": name}

    @property
    def native_value(self) -> int | None:
        return self.coordinator.data.player_values.get(self._player_id)

    @property
    def extra_state_attributes(self) -> dict[str, AttrValue]:
        return self.coordinator.data.player_attributes.get(self._player_id, {})

    @property
    def entity_picture(self) -> str | None:
        return self.coordinator.data.player_pictures.get(self._player_id)


@dataclass(frozen=True, kw_only=True)
class PlayerSensorEntityDescription(SensorEntityDescription):
    """Värde, attribut och bild – alla läses ur PlayerData."""

    value_fn: Callable[[PlayerData], str | int | None]
    attributes_fn: Callable[[PlayerData], dict[str, AttrValue]] = lambda _: {}
    picture_fn: Callable[[PlayerData], str | None] = lambda _: None


PLAYER_SENSORS: Final[tuple[PlayerSensorEntityDescription, ...]] = (
    PlayerSensorEntityDescription(
        key="season_matches",
        translation_key="player_season_matches",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: d.season_matches,
        attributes_fn=lambda d: d.season_attributes,
    ),
    PlayerSensorEntityDescription(
        key="season_points",
        translation_key="player_season_points",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: d.season_points,
    ),
    PlayerSensorEntityDescription(
        key="points",
        translation_key="player_points",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: d.profile.points,
        attributes_fn=lambda d: d.points_attributes,
        picture_fn=lambda d: d.profile.image_url,
    ),
    PlayerSensorEntityDescription(
        key="goals",
        translation_key="player_goals",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: d.profile.goals,
    ),
    PlayerSensorEntityDescription(
        key="assists",
        translation_key="player_assists",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: d.profile.assists,
    ),
    PlayerSensorEntityDescription(
        key="matches",
        translation_key="player_matches",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: d.profile.matches,
    ),
    PlayerSensorEntityDescription(
        key="penalty_minutes",
        translation_key="player_penalty_minutes",
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        value_fn=lambda d: d.profile.penalty_minutes,
    ),
    PlayerSensorEntityDescription(
        key="club",
        translation_key="player_club",
        value_fn=lambda d: d.profile.club or None,
        attributes_fn=lambda d: d.club_attributes,
        picture_fn=lambda d: d.club_logo,
    ),
)


class PlayerProfileSensor(PlayerEntity, SensorEntity):
    """Sensor för en bevakad spelare."""

    entity_description: PlayerSensorEntityDescription
    # Karriär- och tävlingslistor kan vara långa: sparas inte i historiken.
    _unrecorded_attributes = frozenset({"career", "competitions"})

    def __init__(
        self,
        coordinator: PlayerCoordinator,
        description: PlayerSensorEntityDescription,
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> str | int | None:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, AttrValue]:
        return self.entity_description.attributes_fn(self.coordinator.data)

    @property
    def entity_picture(self) -> str | None:
        return self.entity_description.picture_fn(self.coordinator.data)


@callback
def _remove_unused(
    hass: HomeAssistant, entry: InnebandyConfigEntry, keys: set[str]
) -> None:
    """Ta bort sensorer som inte gäller posten längre, t.ex. Trupp för en
    hall (skapades i äldre versioner) eller Innebandy Play när det stängts av."""
    registry = er.async_get(hass)
    for key in keys:
        entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_{key}"
        )
        if entity_id is not None:
            registry.async_remove(entity_id)
