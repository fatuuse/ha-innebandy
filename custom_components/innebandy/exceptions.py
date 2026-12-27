"""Undantag för Innebandy-integrationen. Inga aiohttp/homeassistant-importer.

Varje fel säger om det är tillfälligt (``transient``): nätverksfel, timeout,
överbelastning (429) och serverfel (5xx) går över av sig själva och försöks
igen snart. Övriga fel (t.ex. 400/403) är permanenta tills något ändras, och
då väntar integrationen längre innan nästa försök.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

# Nästa försök efter ett misslyckat anrop (sekunder): snart för tillfälliga
# fel, mer sällan för permanenta så att API:et inte belastas i onödan.
TRANSIENT_RETRY_INTERVAL: Final = 5 * 60
PERMANENT_RETRY_INTERVAL: Final = 60 * 60

# HTTP-statusar som betyder "försök igen strax".
TRANSIENT_HTTP_STATUSES: Final = frozenset({408, 425, 429, 500, 502, 503, 504})


def is_transient_status(status: int) -> bool:
    """Sant för statusar som brukar gå över av sig själva."""
    return status in TRANSIENT_HTTP_STATUSES or status >= 500


class IbisError(Exception):
    """Basklass för alla fel från integrationens API-lager."""

    transient: bool = False


class IbisApiError(IbisError):
    """HTTP-fel från api.innebandy.se, med statuskod."""

    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"HTTP {status}: {body[:200]}")
        self.status = status
        self.body = body[:200]
        self.transient = is_transient_status(status)


class IbisConnectionError(IbisError):
    """Nätverksfel eller timeout vid anrop mot API:et."""

    transient = True


class IbisAuthError(IbisError):
    """Det gick inte att hämta token (startkit) från API:et.

    Med status satt (HTTP-fel från startkit) avgör statusen om felet är
    tillfälligt; ett svar utan token räknas som permanent.
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.transient = status is not None and is_transient_status(status)


def raise_if_cancelled(results: Iterable[object]) -> None:
    """Släpp igenom avbrott från asyncio.gather(..., return_exceptions=True).

    gather lämnar då tillbaka CancelledError (och andra BaseException som
    inte är Exception) som vanliga resultat. De ska inte behandlas som ett
    API-fel utan avbryta uppdateringen. Efter anropet är varje kvarvarande
    BaseException ett vanligt Exception, så `isinstance(r, BaseException)`
    räcker (och ger mypy rätt typ för övriga resultat).
    """
    for result in results:
        if isinstance(result, BaseException) and not isinstance(result, Exception):
            raise result


def retry_interval(err: IbisError, current: float) -> float:
    """Sekunder till nästa uppdatering efter felet.

    Tillfälliga fel försöks igen inom TRANSIENT_RETRY_INTERVAL även när det
    annars är ett dygn mellan uppdateringarna; permanenta fel väntar minst
    PERMANENT_RETRY_INTERVAL.
    """
    if err.transient:
        return min(current, TRANSIENT_RETRY_INTERVAL)
    return max(current, PERMANENT_RETRY_INTERVAL)
