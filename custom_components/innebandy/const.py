"""Konstanter för Innebandy-integrationen.

OBS: Denna modul får inte importera från aiohttp eller homeassistant –
den är en beroende för de rena, testbara modulerna models.py och
summaries.py (och transitivt parsing.py).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum, StrEnum
from typing import Final

DOMAIN: Final = "innebandy"

API_BASE: Final = "https://api.innebandy.se/v2/api"
STARTKIT_URL: Final = f"{API_BASE}/auth/startkit"
HANDSHAKE_URL: Final = f"{API_BASE}/auth/handshake"
SEARCH_URL: Final = f"{API_BASE}/public/search"

TOKEN_EXPIRY_BUFFER: Final = 120  # sekunder

CURRENT_SEASON_ID: Final = 44  # fallback om säsongen inte kan hämtas
SEASON_AUTO: Final = 0  # options-värde: hämta aktuell säsong från API:et
SEASONS_URL: Final = f"{API_BASE}/public/seasons"
STATS_BASE: Final = "https://stats.innebandy.se"

# Under aktiv match görs ändå en full hämtning minst så här ofta (sekunder).
POLL_INTERVAL_IDLE: Final = 900
# Utan match i närheten: uppdatera högst så här sällan (sekunder).
POLL_INTERVAL_NEAR: Final = 2 * 3600  # nästa match inom NEAR_WINDOW
POLL_INTERVAL_FAR: Final = 24 * 3600  # nästa match längre bort, eller ingen
NEAR_WINDOW: Final = 24 * 3600
POLL_INTERVAL_MIN: Final = 60
# Matchdetaljer hämtas vid ändrad ställning/status, och annars var N:e pollning.
DETAIL_EVERY: Final = 3

CONF_LIVE_INTERVAL: Final = "live_interval"
CONF_EVENTS: Final = "events"
CONF_PLAY: Final = "play"
CONF_PLAY_CHANNEL: Final = "play_channel"

# Innebandy Play (Solidsport). Publikt API utan inloggning.
PLAY_API: Final = "https://solidsport.com/api/play_v1"
PLAY_BASE: Final = "https://play.innebandy.se"
PLAY_ROOT_CHANNEL: Final = "innebandyplay"
# Kring och under match kontrolleras sändningar högst så här ofta.
PLAY_LIVE_INTERVAL: Final = 5 * 60

# Påminnelse om laguppställning: kontrolleras från LINEUP_WARNING före
# avspark, var LINEUP_RECHECK:e sekund tills spelare finns inlagda, och en
# gång till när matchen startat (senaste uppställningen).
LINEUP_WARNING: Final = 72 * 3600
LINEUP_RECHECK: Final = 6 * 3600
LIVE_INTERVAL_OPTIONS: Final = (30, 60, 120)

CONF_TYPE: Final = "type"
CONF_OBJECT_ID: Final = "object_id"
CONF_OBJECT_NAME: Final = "object_name"
CONF_SEASON_ID: Final = "season_id"

# Plattformsnamn. Hålls som vanlig sträng (inte homeassistant.const.Platform)
# eftersom denna modul importeras av de HA-fria testbara modulerna.
PLATFORMS: Final[list[str]] = ["button", "calendar", "event", "sensor"]
PLAYER_PLATFORMS: Final[list[str]] = ["button", "sensor"]


class ObjectType(StrEnum):
    """Vad en config entry pekar på."""

    VENUE = "venue"
    TEAM = "team"
    PLAYER = "player"


# Automatisk säsong kontrolleras en gång per månad (nytt försök efter en
# timme vid fel), så att säsongsskiftet tas upp utan omstart.
SEASON_CHECK_INTERVAL: Final = 30 * 24 * 3600

# En tävling utan tabell (vanligt i ungdomsserier) kontrolleras igen en
# gång i veckan i stället för varje dygn och efter varje match.
EMPTY_STANDINGS_RECHECK: Final = 7 * 24 * 3600

# Spelare: statistik och licens ändras sällan, en hämtning per dygn räcker.
PLAYER_REFRESH_INTERVAL: Final = 24 * 3600


@dataclass(frozen=True, slots=True)
class PollProfile:
    """Uppdateringstakt per typ av config entry (sekunder).

    Hallar används mest som kalender och har ofta matcher i följd hela
    dagen, så de hämtas en gång per dygn och utan snabbpolling under match.
    """

    near: int  # nästa match inom NEAR_WINDOW
    far: int  # nästa match längre bort, eller ingen
    full_fetch: (
        int  # lag: full hämtning (alla tävlingar) minst så här ofta under aktiv match
    )
    live_interval: int  # standard för alternativet live-intervall
    events: bool  # standard för alternativet matchhändelser
    live_polling: bool = True  # snabbpolling kring och under match


POLL_PROFILES: Final = {
    ObjectType.TEAM: PollProfile(
        near=POLL_INTERVAL_NEAR,
        far=POLL_INTERVAL_FAR,
        # Under match räcker tävlingen med den aktiva matchen; övriga
        # tävlingar hämtas när matchen är slut, eller som reserv var 3:e timme.
        full_fetch=3 * 3600,
        live_interval=120,
        events=True,
    ),
    ObjectType.VENUE: PollProfile(
        near=24 * 3600,
        far=24 * 3600,
        full_fetch=24 * 3600,  # används inte: hallar hämtar alltid hela listan
        live_interval=120,  # används inte: ingen snabbpolling
        events=False,
        live_polling=False,
    ),
}


class ObjectTypeId(IntEnum):
    """ObjectTypeID enligt /public/search – bekräftat från API-svar."""

    TEAM = 1
    VENUE = 8
    PERSON = 47  # ObjectID är PlayerID (för /public/players/{id})


class MatchStatus(IntEnum):
    """MatchStatus enligt API-specen (IBIS v2, Match.MatchStatus)."""

    UNKNOWN = 0
    PLANNED = 1
    IN_PROGRESS = 2
    INTERMISSION = 3
    FINISHED = 4


LIVE_STATUSES: Final = frozenset({MatchStatus.IN_PROGRESS, MatchStatus.INTERMISSION})

EVENT_MATCH_EVENT: Final = f"{DOMAIN}_match_event"
EVENT_MATCH_CHANGED: Final = f"{DOMAIN}_match_changed"

CONF_PLAYERS: Final = "players"

# Långsam data (tabell, spelarstatistik) hämtas vid start och direkt efter
# slutsignal; som reserv dessutom så här ofta.
SLOW_RETRY_INTERVAL: Final = 3600  # nytt försök efter fel
SLOW_REFRESH_INTERVAL: Final = 24 * 3600
# Snabbpolling börjar så här långt före avsparken och pågår högst så här
# länge efter avsparken (om ingen slutstatus kommer).
PRE_MATCH_WINDOW: Final = 30 * 60
MAX_MATCH_LENGTH: Final = 3 * 3600


class EventType(StrEnum):
    """Fältet "type" i eventet innebandy_match_event."""

    GOAL = "goal"
    ASSIST = "assist"
    PENALTY = "penalty"
    MATCH_STARTED = "match_started"
    PERIOD_ENDED = "period_ended"
    PERIOD_STARTED = "period_started"
    MATCH_ENDED = "match_ended"
    BROADCAST_STARTED = "broadcast_started"
    HIGHLIGHT = "highlight"
    LINEUP_MISSING = "lineup_missing"


class ChangeType(StrEnum):
    """Fältet "change" i eventet innebandy_match_changed."""

    TIME = "time"
    VENUE = "venue"
    CANCELLED = "cancelled"
    POSTPONED = "postponed"


class Outcome(StrEnum):
    """Utfall för det bevakade laget i en avslutad match."""

    WIN = "win"
    DRAW = "draw"
    LOSS = "loss"


# Händelsetyp för ändrad tid/hall eller inställd/uppskjuten match i
# händelseentiteten (motsvarar eventet innebandy_match_changed).
MATCH_CHANGED: Final = "match_changed"
EVENT_ENTITY_TYPES: Final = [*(str(t) for t in EventType), MATCH_CHANGED]
