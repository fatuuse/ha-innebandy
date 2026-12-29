"""Filtret som hindrar dubbla händelser på eventbussen."""

from __future__ import annotations

from custom_components.innebandy.const import ChangeType, EventType
from custom_components.innebandy.dedupe import (
    DEDUPE_TTL,
    EventDeduplicator,
    change_key,
    event_key,
)
from custom_components.innebandy.models import IbisEvent, MatchChange


def _ended(match_id: int = 1) -> IbisEvent:
    return IbisEvent(
        type=EventType.MATCH_ENDED, match="A – B", match_id=match_id, score="2 – 1"
    )


def test_samma_slutsignal_skickas_en_gang():
    dedupe = EventDeduplicator()
    assert dedupe.first_time(event_key(_ended()))
    assert not dedupe.first_time(event_key(_ended()))  # t.ex. från hallen
    assert dedupe.first_time(event_key(_ended(match_id=2)))


def test_mal_och_assist_skiljs_at():
    goal = IbisEvent(EventType.GOAL, "A – B", 1, "1 – 0", 1, "02:00", 10, "Spelare A")
    assist = IbisEvent(
        EventType.ASSIST, "A – B", 1, "1 – 0", 1, "02:00", 10, "Spelare B"
    )
    dedupe = EventDeduplicator()
    assert dedupe.first_time(event_key(goal))
    assert dedupe.first_time(event_key(assist))
    assert not dedupe.first_time(event_key(goal))


def test_andring_per_nytt_varde():
    dedupe = EventDeduplicator()
    first = MatchChange(ChangeType.TIME, "A – B", 1, "t0", "t1")
    again = MatchChange(ChangeType.TIME, "A – B", 1, "t0", "t1")
    later = MatchChange(ChangeType.TIME, "A – B", 1, "t1", "t2")
    assert dedupe.first_time(change_key(first))
    assert not dedupe.first_time(change_key(again))
    assert dedupe.first_time(change_key(later))


def test_glomms_efter_ttl():
    clock = [0.0]
    dedupe = EventDeduplicator(clock=lambda: clock[0])
    assert dedupe.first_time(event_key(_ended()))
    clock[0] += DEDUPE_TTL + 1
    assert dedupe.first_time(event_key(_ended()))


def test_lag_har_foretrade():
    dedupe = EventDeduplicator()
    assert not dedupe.team_tracks(1)
    dedupe.set_team_matches("lag", [1, 2])
    assert dedupe.team_tracks(1)
    assert not dedupe.team_tracks(3)
    # Ny uppdatering ersätter listan.
    dedupe.set_team_matches("lag", [3])
    assert not dedupe.team_tracks(1)
    assert dedupe.team_tracks(3)
    # Urladdad eller misslyckad lagpost: hallen tar över.
    dedupe.remove_entry("lag")
    assert not dedupe.team_tracks(3)
    dedupe.remove_entry("finns-inte")


def test_lineup_paminnelse_per_lag() -> None:
    """Två bevakade lag som möts får var sin påminnelse."""

    def reminder(team: str) -> IbisEvent:
        return IbisEvent(
            type=EventType.LINEUP_MISSING,
            match="Testlag A – Testlag B",
            match_id=1,
            score=None,
            team=team,
        )

    dedupe = EventDeduplicator()
    assert dedupe.first_time(event_key(reminder("Testlag A")))
    assert dedupe.first_time(event_key(reminder("Testlag B")))
    assert not dedupe.first_time(event_key(reminder("Testlag A")))
