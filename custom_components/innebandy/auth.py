"""Autentisering mot api.innebandy.se."""

from __future__ import annotations

import asyncio
import base64
import importlib
import json
import logging
from datetime import UTC, datetime, timedelta
from types import ModuleType
from typing import Final

import aiohttp

from .const import HANDSHAKE_URL, STARTKIT_URL, TOKEN_EXPIRY_BUFFER
from .exceptions import IbisAuthError, IbisConnectionError

try:
    _signing: ModuleType | None = importlib.import_module(f"{__package__}.signing")
except ImportError:  # signing.py får utelämnas när koden delas
    _signing = None

_LOGGER = logging.getLogger(__name__)

# Antal misslyckade handshakes i följd innan användaren får ett ärende i Reparationer.
HANDSHAKE_FAILURE_THRESHOLD: Final = 3


# Används om tokenet inte har ett läsbart exp-claim (observerad livslängd).
DEFAULT_TOKEN_LIFETIME: Final = timedelta(minutes=28)


def token_expiry(token: str, now: datetime) -> datetime:
    """Utgångstid ur JWT:ets exp-claim, annars now + DEFAULT_TOKEN_LIFETIME.

    Signaturen kontrolleras inte; värdet används bara för att veta när ett
    nytt token ska hämtas. Ett exp som redan passerat eller ligger orimligt
    långt fram (mer än ett dygn) ignoreras.
    """
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        exp = datetime.fromtimestamp(float(claims["exp"]), UTC)
    except (IndexError, KeyError, TypeError, ValueError, OverflowError):
        return now + DEFAULT_TOKEN_LIFETIME
    if not now < exp <= now + timedelta(days=1):
        return now + DEFAULT_TOKEN_LIFETIME
    return exp


def _consume_exception(task: asyncio.Future[None]) -> None:
    """Hämta ut felet ur förnyelsen även om alla väntande avbrutits, så att
    asyncio inte varnar för ett fel som aldrig lästs."""
    if not task.cancelled():
        task.exception()


class IbisAuth:
    """Hanterar startkit + handshake, token-förnyelse och signering."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session
        self._token: str | None = None
        self._expires_at: datetime | None = None
        self._session_secret: str | None = None
        self._clock_offset_ms: int = 0
        # Misslyckade handshakes i följd; 0 efter en lyckad.
        self.handshake_failures: int = 0
        # Klienten delas mellan config entries: bara en förnyelse åt gången.
        # Förnyelsen körs som en egen uppgift som alla väntar på, så att en
        # anropare som avbryts inte avbryter förnyelsen för de andra.
        self._refresh_task: asyncio.Future[None] | None = None
        # Räknas upp för varje nytt token. Ett anrop som fått 401 med ett
        # äldre token behöver inte förnya igen (någon annan har redan gjort det).
        self.generation: int = 0

    @property
    def token_expires_at(self) -> datetime | None:
        """Tokenets utgångstid (för diagnostik, aldrig själva tokenet)."""
        return self._expires_at

    @property
    def has_session_secret(self) -> bool:
        """True om handshake gav en signeringshemlighet."""
        return self._session_secret is not None

    @property
    def signing_available(self) -> bool:
        """True om signing.py finns med i koden."""
        return _signing is not None

    def _token_valid(self) -> bool:
        return bool(
            self._token
            and self._expires_at
            and datetime.now(UTC)
            < self._expires_at - timedelta(seconds=TOKEN_EXPIRY_BUFFER)
        )

    async def ensure_token(self) -> str:
        """Returnera ett giltigt token; hämta nytt vid behov.

        Låset gör att samtidiga anropare väntar på samma förnyelse i stället
        för att hämta var sitt token.
        """
        if not self._token_valid():
            await self._shared_refresh()
        if self._token is None:
            raise IbisAuthError("inget token efter startkit")
        return self._token

    async def refresh(self, stale_generation: int | None = None) -> None:
        """Tvinga fram nytt token + handshake (t.ex. vid 401).

        Med stale_generation (generationen anropet signerades med) görs
        ingen ny förnyelse om token redan bytts sedan dess; tio samtidiga
        401:or ger alltså en förnyelse, inte tio.
        """
        if stale_generation is not None and stale_generation != self.generation:
            return
        await self._shared_refresh()

    async def _shared_refresh(self) -> None:
        """Starta en förnyelse eller vänta på den som redan pågår."""
        task = self._refresh_task
        if task is None or task.done():
            task = asyncio.ensure_future(self._refresh())
            task.add_done_callback(_consume_exception)
            self._refresh_task = task
        await asyncio.shield(task)

    async def _refresh(self) -> None:
        try:
            async with self._session.get(STARTKIT_URL) as resp:
                if not resp.ok:
                    body = await resp.text()
                    _LOGGER.debug("startkit HTTP %d: %s", resp.status, body[:200])
                    raise IbisAuthError(f"startkit HTTP {resp.status}", resp.status)
                data = await resp.json(content_type=None)
            token = data["accessToken"]
            if not isinstance(token, str) or not token:
                raise TypeError("accessToken")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise IbisConnectionError(str(err)) from err
        except (KeyError, TypeError, ValueError) as err:
            raise IbisAuthError("startkit saknar accessToken") from err

        self._token = token
        self.generation += 1
        self._expires_at = token_expiry(token, datetime.now(UTC))
        _LOGGER.debug(
            "Nytt token hämtat (giltigt till %s)", self._expires_at.isoformat()
        )
        await self._handshake()

    async def _handshake(self) -> None:
        """POST /auth/handshake – ger ss (signeringshemlighet), st (servertid) och vf.

        Session-cookien från svaret behövs på alla signerade anrop; aiohttp-
        sessionens cookiejar sköter det automatiskt. Utan signing.py spars
        ingen hemlighet och anropen går osignerade (API:et avvisar dem).
        """
        if self._token is None:
            return
        headers = {"Authorization": f"Bearer {self._token}"}
        try:
            async with self._session.post(
                HANDSHAKE_URL, headers=headers, data=b""
            ) as resp:
                if not resp.ok:
                    body = await resp.text()
                    _LOGGER.debug("handshake HTTP %d: %s", resp.status, body[:200])
                    self._handshake_failed(f"HTTP {resp.status}")
                    return
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            _LOGGER.debug("handshake misslyckades: %s", type(err).__name__)
            self._handshake_failed(type(err).__name__)
            return

        self.handshake_failures = 0
        if _signing is not None:
            self._session_secret, self._clock_offset_ms, verified = (
                _signing.extract_session(data)
            )
            _LOGGER.debug("handshake OK (verifierad=%s)", verified)
        else:
            _LOGGER.debug("handshake OK (signering avstängd – signing.py saknas)")

    def _handshake_failed(self, reason: str) -> None:
        """Räkna ett misslyckat handshake; varna en gång vid gränsen."""
        self.handshake_failures += 1
        if self.handshake_failures == HANDSHAKE_FAILURE_THRESHOLD:
            _LOGGER.warning(
                "Handshake mot Innebandy-API:et har misslyckats %d gånger i "
                "följd (%s); anropen kan inte signeras",
                self.handshake_failures,
                reason,
            )

    def get_headers(self) -> dict[str, str]:
        if not self._token:
            return {}
        return {"Authorization": f"Bearer {self._token}"}

    def signed_headers(self, method: str, path: str, body: str = "") -> dict[str, str]:
        """Bearer-header + X-Signature/X-Timestamp/X-Nonce för ett anrop.

        method  HTTP-verb versalt
        path    hela pathname+query, t.ex. "/v2/api/public/venues/222222"
        body    exakt request-body som text, "" för GET
        """
        headers = self.get_headers()
        if _signing is None or not self._session_secret:
            return headers
        headers.update(
            _signing.build_signed_headers(
                method, path, body, self._session_secret, self._clock_offset_ms
            )
        )
        return headers
