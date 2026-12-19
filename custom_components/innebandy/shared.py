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

import aiohttp
from homeassistant.const import EVENT_HOMEASSISTANT_CLOSE
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.util.hass_dict import HassKey

from .api import IbisApiClient
from .auth import IbisAuth
from .const import DOMAIN
from .dedupe import EventDeduplicator


@dataclass
class SharedClient:
    """Klienten och vilka poster som använder den."""

    client: IbisApiClient
    session: aiohttp.ClientSession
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
        created = SharedClient(IbisApiClient(session, IbisAuth(session)), session)

        @callback
        def _on_close(_event: Event) -> None:
            created.unsub_close = None
            _async_close(hass)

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
    """Ta bort den delade klienten och stäng sessionen."""
    shared = hass.data.pop(DATA_SHARED, None)
    if shared is None:
        return
    if shared.unsub_close is not None:
        shared.unsub_close()
        shared.unsub_close = None
    # detach() är synkron och är det Home Assistant själv använder vid
    # avstängning; inga anrop pågår när sista posten laddats ur.
    shared.session.detach()
