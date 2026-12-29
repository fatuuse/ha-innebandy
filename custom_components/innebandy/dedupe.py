"""Filter så att samma händelse bara skickas en gång på eventbussen.

Bevakar flera poster samma match (t.ex. ett lag och hallen det spelar i,
eller två lag som möter varandra) ser alla samma mål och samma slutsignal.
Filtret delas mellan posterna. Inga homeassistant-importer, testbart.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Hashable, Iterable
from typing import Final

from .models import IbisEvent, MatchChange

# Så länge en skickad händelse kommer ihåg (sekunder).
DEDUPE_TTL: Final = 6 * 3600


def event_key(event: IbisEvent) -> tuple[Hashable, ...]:
    """Mål/assist/utvisning per händelse-ID, statusbyten per match och typ.

    team ingår: ett mål har samma lag för alla som ser det, men påminnelsen
    om laguppställning gäller ett visst lag (två bevakade lag kan mötas).
    """
    return (
        "event",
        str(event.type),
        event.match_id,
        event.event_id,
        event.player,
        event.team,
    )


def change_key(change: MatchChange) -> tuple[Hashable, ...]:
    return ("change", str(change.change), change.match_id, change.new)


class EventDeduplicator:
    """Kommer ihåg skickade händelser i DEDUPE_TTL sekunder.

    Håller också reda på vilka matcher varje lagpost bevakar. Lag har
    företräde: en hall skickar inte händelser för en match som ett lag
    bevakar, så att eventets name blir lagets och inte hallens.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._seen: dict[tuple[Hashable, ...], float] = {}
        self._team_matches: dict[str, frozenset[int]] = {}

    def set_team_matches(self, entry_id: str, match_ids: Iterable[int]) -> None:
        """Matcher som en lagpost bevakar (efter en lyckad uppdatering)."""
        self._team_matches[entry_id] = frozenset(match_ids)

    def remove_entry(self, entry_id: str) -> None:
        """Lagposten är urladdad eller uppdateringen misslyckades."""
        self._team_matches.pop(entry_id, None)

    def team_tracks(self, match_id: int) -> bool:
        """True om någon lagpost bevakar matchen."""
        return any(match_id in ids for ids in self._team_matches.values())

    def first_time(self, key: tuple[Hashable, ...]) -> bool:
        """True första gången nyckeln ses (inom DEDUPE_TTL)."""
        now = self._clock()
        self._seen = {k: t for k, t in self._seen.items() if now - t < DEDUPE_TTL}
        if key in self._seen:
            return False
        self._seen[key] = now
        return True
