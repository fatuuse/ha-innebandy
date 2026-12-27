"""En API-klient delad mellan alla config entries.

Alla poster använder samma klient: ett token, en handshake och en kort
GET-cache, och samma filter för händelser på eventbussen. Bevakas både en hall och ett lag som spelar där hämtas samma
match eller tävling bara en gång. Klienten lagras i hass.data eftersom den
inte hör till en enskild config entry; den tas bort när sista posten
laddas ur.

Sessionen skapas med auto_cleanup=False. Annars knyter Home Assistant den
till posten som råkade skapa den och stänger den när just den posten laddas
om, trots att övriga poster fortfarande använder den ("Session is closed").
Sessionen stängs i stället när sista posten laddas ur eller vid avstängning.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final

import aiohttp
from homeassistant.const import EVENT_HOMEASSISTANT_CLOSE
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util.hass_dict import HassKey

from .api import IbisApiClient
from .auth import HANDSHAKE_FAILURE_THRESHOLD, IbisAuth
from .const import DOMAIN
from .dedupe import EventDeduplicator
from .exceptions import IbisApiError, IbisAuthError, IbisError
from .play import PlayClient


@dataclass
class SharedClient:
    """Klienten och vilka poster som använder den."""

    client: IbisApiClient
    session: aiohttp.ClientSession
    play: PlayClient
    entry_ids: set[str] = field(default_factory=set)
    # Gemensamt filter: samma händelse skickas bara en gång på eventbussen.
    dedupe: EventDeduplicator = field(default_factory=EventDeduplicator)
    unsub_close: Callable[[], None] | None = None


DATA_SHARED: HassKey[SharedClient] = HassKey(DOMAIN)


@callback
def async_get_shared(hass: HomeAssistant, entry_id: str) -> SharedClient:
    """Hämta (eller skapa) det delade och registrera posten."""
    shared = hass.data.get(DATA_SHARED)
    if shared is not None and shared.session.closed:
        _async_close(hass)
        shared = None
    if shared is None:
        session = async_create_clientsession(hass, auto_cleanup=False)
        created = SharedClient(
            IbisApiClient(session, IbisAuth(session)), session, PlayClient(session)
        )

        async def _on_close(_event: Event) -> None:
            created.unsub_close = None
            if hass.data.get(DATA_SHARED) is created:
                hass.data.pop(DATA_SHARED, None)
            await created.session.close()

        created.unsub_close = hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_CLOSE, _on_close
        )
        hass.data[DATA_SHARED] = created
        shared = created
    shared.entry_ids.add(entry_id)
    return shared


@callback
def async_release_shared_client(hass: HomeAssistant, entry_id: str) -> None:
    """Avregistrera posten; ta bort klienten när ingen använder den."""
    shared = hass.data.get(DATA_SHARED)
    if shared is None:
        return
    shared.entry_ids.discard(entry_id)
    shared.dedupe.remove_entry(entry_id)
    if not shared.entry_ids:
        _async_close(hass)


@callback
def _async_close(hass: HomeAssistant) -> None:
    """Ta bort den delade klienten och stäng sessionen.

    Klienten tas bort direkt (en omladdning får då en ny session), och
    sessionen stängs asynkront med close(). Den bygger på Home Assistants
    gemensamma connector, som inte ägs av sessionen och därför lämnas öppen
    för andra integrationer; close() släpper bara sessionens egna resurser.
    """
    shared = hass.data.pop(DATA_SHARED, None)
    if shared is None:
        return
    if shared.unsub_close is not None:
        shared.unsub_close()
        shared.unsub_close = None
    if not shared.session.closed:
        hass.async_create_task(shared.session.close(), "innebandy: stäng delad session")


HANDSHAKE_ISSUE: Final = "handshake_failed"


@callback
def sync_handshake_issue(hass: HomeAssistant, auth: IbisAuth) -> None:
    """Visa ett ärende i Reparationer när handshake misslyckas upprepade
    gånger (annars blir det bara svårbegripliga 401:or), och ta bort det
    när ett handshake lyckas igen."""
    if auth.handshake_failures >= HANDSHAKE_FAILURE_THRESHOLD:
        ir.async_create_issue(
            hass,
            DOMAIN,
            HANDSHAKE_ISSUE,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=HANDSHAKE_ISSUE,
            translation_placeholders={"count": str(auth.handshake_failures)},
        )
    elif auth.handshake_failures == 0:
        ir.async_delete_issue(hass, DOMAIN, HANDSHAKE_ISSUE)


def update_failed(err: IbisError) -> UpdateFailed:
    """Översatt UpdateFailed för ett fel från API-lagret.

    Tillfälliga HTTP-fel (429/5xx) får ett eget meddelande, så att det syns
    att integrationen försöker igen av sig själv.
    """
    if isinstance(err, IbisApiError):
        key = "api_unavailable" if err.transient else "api_error"
        return UpdateFailed(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"status": str(err.status)},
        )
    if isinstance(err, IbisAuthError):
        return UpdateFailed(translation_domain=DOMAIN, translation_key="auth_error")
    return UpdateFailed(translation_domain=DOMAIN, translation_key="connection_error")
