"""Tester för api.py: URL-kodning, signerat request-flöde, retry och
team-matcher via competitions – med fejkad aiohttp-session (inget nät).
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from custom_components.innebandy import api as api_module
from custom_components.innebandy.api import IbisApiClient, _encode_query
from custom_components.innebandy.auth import IbisAuth
from custom_components.innebandy.const import API_BASE
from custom_components.innebandy.exceptions import (
    IbisApiError,
    IbisAuthError,
    IbisConnectionError,
)
from custom_components.innebandy.parsing import _parse_datetime
from custom_components.innebandy.signing import sign_message

# ---------------------------------------------------------------- helpers


class FakeResponse:
    def __init__(self, status: int, body: Any) -> None:
        self._body = body
        self.status = status
        self.ok = status < 400

    async def text(self) -> str:
        if isinstance(self._body, str):
            return self._body
        return json.dumps(self._body)

    async def json(self, **_kwargs: Any) -> Any:
        if isinstance(self._body, str):
            return json.loads(self._body) if self._body else None
        return self._body


class FakeContext:
    def __init__(self, response: FakeResponse) -> None:
        self._response = response

    async def __aenter__(self) -> FakeResponse:
        return self._response

    async def __aexit__(self, *exc) -> None:
        return None


class FakeSession:
    """Fejkad aiohttp.ClientSession – spelar in anrop, svarar per URL-prefix."""

    def __init__(self, routes: dict[str, list[Any]]) -> None:
        # routes: URL-prefix -> lista av svar (i turordning; sista upprepas)
        self._routes = routes
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, headers=None, data=None):
        self.calls.append(
            {"method": method, "url": url, "headers": dict(headers or {}), "data": data}
        )
        for prefix, responses in self._routes.items():
            if url.startswith(prefix):
                status, body = responses.pop(0) if len(responses) > 1 else responses[0]
                return FakeContext(FakeResponse(status, body))
        raise AssertionError(f"oväntad URL: {url}")

    def get(self, url: str, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs):
        return self.request("POST", url, **kwargs)


def make_client(session: FakeSession) -> IbisApiClient:
    client = IbisApiClient(session, IbisAuth(session))
    client._auth._token = "fake-token"
    client._auth._expires_at = datetime.now(UTC) + timedelta(minutes=28)
    client._auth._session_secret = "ss-key"
    client._auth._clock_offset_ms = 0
    return client


def route(base: str, *responses) -> dict[str, list[Any]]:
    return {f"{API_BASE}{base}": [(s, b) for s, b in responses]}


# ------------------------------------------------------------ URL-kodning


def test_encode_query_behaller_dollar_och_anvander_procent20():
    encoded = _encode_query({"$filter": "ObjectTypeID eq 8"})
    assert encoded == "$filter=ObjectTypeID%20eq%208"


def test_url_with_query_lagger_till_fragetecken():
    session = FakeSession({})
    client = make_client(session)
    url = client._url_with_query(f"{API_BASE}/public/search", {"$filter": "a eq 1"})
    assert url == f"{API_BASE}/public/search?$filter=a%20eq%201"


# --------------------------------------------------------- signerat anrop


def test_request_skickar_signerade_headers():
    session = FakeSession(route("/public/venues/222222", (200, {"Name": "Hallen"})))
    client = make_client(session)

    result = asyncio.run(client.validate_venue(222222))

    assert result == "Hallen"
    call = session.calls[0]
    assert call["headers"]["Authorization"] == "Bearer fake-token"
    assert call["headers"]["X-Nonce"]
    assert call["headers"]["X-Timestamp"].isdigit()
    expected = sign_message(
        "GET",
        "/v2/api/public/venues/222222",
        call["headers"]["X-Timestamp"],
        call["headers"]["X-Nonce"],
        "",
        "ss-key",
    )
    assert call["headers"]["X-Signature"] == expected


def test_request_post_body_signeras_och_skickas_som_json():
    session = FakeSession(route("/public/search", (200, [])))
    client = make_client(session)

    asyncio.run(client.search_teams("Testlag A"))

    call = session.calls[0]
    assert call["method"] == "POST"
    assert json.loads(call["data"]) == {
        "Query": "Testlag A",
        "IncludeExtendedInformation": True,
    }
    expected = sign_message(
        "POST",
        "/v2/api/public/search?$filter=ObjectTypeID%20eq%201",
        call["headers"]["X-Timestamp"],
        call["headers"]["X-Nonce"],
        call["data"].decode("utf-8"),
        "ss-key",
    )
    assert call["headers"]["X-Signature"] == expected
    assert call["headers"]["Content-Type"] == "application/json"


def test_request_fornyar_vid_signature_refresh():
    session = FakeSession(
        {
            **route(
                "/public/venues/222222",
                (401, '{"Error":"signature_refresh"}'),
                (200, {"Name": "Hallen"}),
            ),
            **route("/auth/startkit", (200, {"accessToken": "ny-token"})),
            **route("/auth/handshake", (200, {"ss": "ss-key2", "st": 0, "vf": False})),
        }
    )
    client = make_client(session)

    assert asyncio.run(client.validate_venue(222222)) == "Hallen"

    # venue-försök 1 + startkit + handshake + venue-försök 2
    assert len(session.calls) == 4
    assert (
        session.calls[0]["headers"]["X-Signature"]
        != session.calls[3]["headers"]["X-Signature"]
    )


def test_request_404_returnerar_none():
    session = FakeSession(route("/public/venues/999", (404, "")))
    client = make_client(session)

    assert asyncio.run(client.validate_venue(999)) is None


def test_request_retry_vid_503(monkeypatch):
    monkeypatch.setattr(api_module, "TRANSIENT_BACKOFF", 0)
    session = FakeSession(
        route("/public/venues/222222", (503, ""), (503, ""), (200, {"Name": "Hallen"}))
    )
    client = make_client(session)

    assert asyncio.run(client.validate_venue(222222)) == "Hallen"
    assert len(session.calls) == 3


def test_request_503_gev_upp_efter_max_retries(monkeypatch):
    monkeypatch.setattr(api_module, "TRANSIENT_BACKOFF", 0)
    session = FakeSession(
        {f"{API_BASE}/public/venues/222222": [(503, "beroende av")] * 10}
    )
    client = make_client(session)

    with pytest.raises(IbisApiError) as exc:
        asyncio.run(client.validate_venue(222222))
    assert exc.value.status == 503
    assert len(session.calls) == api_module.TRANSIENT_RETRIES + 1


def test_request_500_ingen_retry():
    session = FakeSession(route("/public/venues/222222", (500, "internt fel")))
    client = make_client(session)

    with pytest.raises(IbisApiError) as exc:
        asyncio.run(client.validate_venue(222222))
    assert exc.value.status == 500
    assert len(session.calls) == 1


# ------------------------------------------------------- team-matcher


def test_team_matches_via_competitions():
    matches = [
        {
            "MatchID": 1,
            "HomeTeamID": 111111,
            "AwayTeamID": 5,
            "MatchStatus": 1,
            "MatchDateTime": "2026-10-01T18:00:00",
            "HomeTeam": "Testlag A",
            "AwayTeam": "Testlag B",
        },
        {
            "MatchID": 2,
            "HomeTeamID": 7,
            "AwayTeamID": 8,
            "MatchStatus": 1,
            "MatchDateTime": "2026-10-01T18:00:00",
            "HomeTeam": "X",
            "AwayTeam": "Y",
        },
        {
            "MatchID": 3,
            "HomeTeamID": 5,
            "AwayTeamID": 111111,
            "MatchStatus": 1,
            "MatchDateTime": "2026-10-08T18:00:00",
            "HomeTeam": "Testlag B",
            "AwayTeam": "Testlag A",
        },
        {
            "MatchID": 1,
            "HomeTeamID": 111111,
            "AwayTeamID": 5,
            "MatchStatus": 1,
            "MatchDateTime": "2026-10-01T18:00:00",
            "HomeTeam": "Testlag A",
            "AwayTeam": "Testlag B",
        },
    ]
    session = FakeSession(
        {
            f"{API_BASE}/public/seasons/44/teams/111111": [
                (
                    200,
                    {
                        "TeamID": 111111,
                        "Competitions": [
                            {"CompetitionID": 900001},
                            {"CompetitionID": 900002},
                        ],
                    },
                )
            ],
            f"{API_BASE}/public/competitions/900001/matches": [(200, matches)],
            f"{API_BASE}/public/competitions/900002/matches": [(200, [])],
        }
    )
    client = make_client(session)

    result = asyncio.run(client.get_team_matches(44, 111111))

    assert [m.match_id for m in result] == [1, 3]


def test_team_matches_saknat_lag_ger_404():
    session = FakeSession(route("/public/seasons/44/teams/111111", (404, "")))
    client = make_client(session)

    with pytest.raises(IbisApiError) as exc:
        asyncio.run(client.get_team_matches(44, 111111))
    assert exc.value.status == 404


def test_team_matches_cachar_tavlingar():
    session = FakeSession(
        {
            f"{API_BASE}/public/seasons/44/teams/111111": [
                (200, {"Competitions": [{"CompetitionID": 900001}]})
            ],
            f"{API_BASE}/public/competitions/900001/matches": [(200, [])],
        }
    )
    client = make_client(session)

    asyncio.run(client.get_team_matches(44, 111111))
    asyncio.run(client.get_team_matches(44, 111111))

    team_calls = [c for c in session.calls if "/teams/" in c["url"]]
    assert len(team_calls) == 1
    # Andra anropet inom cache-tiden återanvänder även tävlingens matcher.
    assert len(session.calls) == 2
    assert client.stats.cache_hits == 1


def test_venue_matches_404_ger_fel_inte_tom_lista():
    session = FakeSession(route("/public/seasons/44/venues/222222/matches", (404, "")))
    client = make_client(session)

    with pytest.raises(IbisApiError) as exc:
        asyncio.run(client.get_venue_matches(44, 222222))
    assert exc.value.status == 404


# ------------------------------------------------- nätverksfel och auth


class RaisingSession(FakeSession):
    def request(self, method: str, url: str, headers=None, data=None):
        self.calls.append({"method": method, "url": url})
        raise TimeoutError


def test_timeout_blir_connection_error():
    session = RaisingSession({})
    client = make_client(session)

    with pytest.raises(IbisConnectionError):
        asyncio.run(client.validate_venue(222222))
    assert client.stats.errors == 1
    assert client.stats.last_error == "TimeoutError"


def test_startkit_fel_blir_auth_error():
    session = FakeSession(route("/auth/startkit", (500, "fel")))
    client = IbisApiClient(session, IbisAuth(session))

    with pytest.raises(IbisAuthError):
        asyncio.run(client.validate_venue(222222))


def test_stats_raknar_anrop_och_retries(monkeypatch):
    monkeypatch.setattr(api_module, "TRANSIENT_BACKOFF", 0)
    session = FakeSession(
        route("/public/venues/222222", (503, ""), (200, {"Name": "Hallen"}))
    )
    client = make_client(session)

    asyncio.run(client.validate_venue(222222))

    assert client.stats.requests == 2
    assert client.stats.retries == 1
    assert client.stats.last_status == 200


def test_count_requests_raknar_bara_egna_anrop():
    """Två samtidiga uppdateringar på samma klient räknar var för sig."""
    session = FakeSession(
        {
            **route("/public/venues/222222", (200, {"Name": "Hallen"})),
            **route("/public/venues/333333", (200, {"Name": "Hall 2"})),
        }
    )
    client = make_client(session)

    async def one(venue_id: int) -> int:
        with api_module.count_requests() as calls:
            await client.validate_venue(venue_id)
            await asyncio.sleep(0)
        return calls[0]

    async def both() -> list[int]:
        return list(await asyncio.gather(one(222222), one(333333)))

    assert asyncio.run(both()) == [1, 1]
    assert client.stats.requests == 2


def test_aktuell_sasong_loggas_en_gang(caplog):
    seasons = [{"SeasonID": 44, "IsCurrentSeason": True, "Name": "2026/27"}]
    session = FakeSession(route("/public/seasons", (200, seasons), (200, seasons)))
    client = make_client(session)

    async def twice() -> None:
        await client.get_current_season()
        client._cache.clear()
        await client.get_current_season()

    with caplog.at_level("DEBUG", logger="custom_components.innebandy.api"):
        asyncio.run(twice())
    assert sum("Aktuell säsong" in r.message for r in caplog.records) == 1


# --------------------------------------------- signering avstängd (fallback)


def test_request_utan_signing_skickar_bara_bearer():
    session = FakeSession(route("/public/venues/222222", (200, {"Name": "Hallen"})))
    client = make_client(session)
    client._auth._session_secret = None

    asyncio.run(client.validate_venue(222222))

    call = session.calls[0]
    assert call["headers"]["Authorization"] == "Bearer fake-token"
    assert "X-Signature" not in call["headers"]
    assert "X-Timestamp" not in call["headers"]
    assert "X-Nonce" not in call["headers"]


# ------------------------------------------------- tidsnormalisering (UTC)


def test_parse_datetime_naiv_svensk_tid_blir_utc():
    dt = _parse_datetime("2026-09-26T13:00:00")
    assert dt is not None
    assert dt.tzinfo is not None
    assert dt.utcoffset().total_seconds() == 0
    # 13:00 svensk sommartid = 11:00 UTC
    assert (dt.hour, dt.minute) == (11, 0)


def test_parse_datetime_vinter_tid_blir_utc():
    dt = _parse_datetime("2026-01-10T13:00:00")
    assert dt is not None
    # 13:00 svensk vintertid = 12:00 UTC
    assert (dt.hour, dt.minute) == (12, 0)


def test_parse_datetime_redan_aware_bevaras_till_utc():
    dt = _parse_datetime("2026-09-26T13:00:00Z")
    assert dt is not None
    assert dt.utcoffset().total_seconds() == 0


def test_parse_datetime_saknad_tid():
    assert _parse_datetime("") is None
    assert _parse_datetime("0001-01-01T00:00:00") is None
    assert _parse_datetime("inte-en-tid") is None


def test_get_match_detail_hamtar_bara_matchen():
    match = {
        "MatchID": 1,
        "Events": [
            {
                "MatchEventID": 5,
                "MatchID": 1,
                "MatchEventTypeID": 1,
                "Period": 1,
                "Minute": 3,
                "Second": 0,
                "GoalsHomeTeam": 1,
                "GoalsAwayTeam": 0,
                "PlayerName": "Spelare Test",
                "PlayerID": 333333,
            }
        ],
    }
    session = FakeSession(route("/public/matches/1", (200, match)))
    client = make_client(session)

    detail = asyncio.run(client.get_match_detail(1))

    assert [g.scorer_name for g in detail.goals] == ["Spelare Test"]
    # /matcheventtypes finns inte i API:et och anropas inte.
    assert not [c for c in session.calls if "matcheventtypes" in c["url"]]


def test_team_competitions_namn():
    session = FakeSession(
        route(
            "/public/seasons/44/teams/111111",
            (200, {"Competitions": [{"CompetitionID": 900001, "Name": "Testserien"}]}),
        )
    )
    client = make_client(session)

    assert asyncio.run(client.team_competitions(44, 111111)) == {900001: "Testserien"}


def test_get_standings_och_spelare():
    session = FakeSession(
        {
            **route(
                "/public/competitions/900001/standings",
                (
                    200,
                    {"StandingsRows": [{"TeamID": 1, "TeamName": "A", "Position": 1}]},
                ),
            ),
            **route(
                "/public/competitions/900001/playerstatistics",
                (200, {"PlayerStatisticsRows": [{"PlayerID": 333333, "Points": 4}]}),
            ),
        }
    )
    client = make_client(session)

    table = asyncio.run(client.get_standings(900001, "Testserien"))
    stats = asyncio.run(client.get_player_stats([900001], {333333}))

    assert table.rows[0].team_name == "A"
    assert stats[333333].points == 4


def test_venue_matches_ovantat_svar_ger_fel():
    session = FakeSession(
        route("/public/seasons/44/venues/222222/matches", (200, {"Matches": []}))
    )
    client = make_client(session)

    with pytest.raises(IbisApiError):
        asyncio.run(client.get_venue_matches(44, 222222))


def test_venue_matches_tom_lista_ar_ok():
    session = FakeSession(route("/public/seasons/44/venues/222222/matches", (200, [])))
    client = make_client(session)

    assert asyncio.run(client.get_venue_matches(44, 222222)) == []


def test_samtidiga_get_delar_anrop():
    session = FakeSession(route("/public/venues/222222", (200, {"Name": "Hallen"})))
    client = make_client(session)

    async def both():
        return await asyncio.gather(
            client.validate_venue(222222), client.validate_venue(222222)
        )

    assert asyncio.run(both()) == ["Hallen", "Hallen"]
    assert len(session.calls) == 1
    assert client.stats.cache_hits == 1


def test_fel_cachas_inte():
    session = FakeSession(
        route("/public/venues/222222", (500, "fel"), (200, {"Name": "Hallen"}))
    )
    client = make_client(session)

    with pytest.raises(IbisApiError):
        asyncio.run(client.validate_venue(222222))
    assert asyncio.run(client.validate_venue(222222)) == "Hallen"


def test_cache_gar_ut(monkeypatch):
    session = FakeSession(
        route(
            "/public/venues/222222",
            (200, {"Name": "Gammal"}),
            (200, {"Name": "Ny"}),
        )
    )
    client = make_client(session)
    clock = [1000.0]
    monkeypatch.setattr(api_module.time, "monotonic", lambda: clock[0])

    assert asyncio.run(client.validate_venue(222222)) == "Gammal"
    clock[0] += api_module.GET_CACHE_TTL + 1
    assert asyncio.run(client.validate_venue(222222)) == "Ny"


def test_samtidiga_anrop_hamtar_ett_token():
    session = FakeSession(
        {
            **route("/auth/startkit", (200, {"accessToken": "ny-token"})),
            **route("/auth/handshake", (200, {"ss": "ss-key", "st": 0, "vf": False})),
            **route("/public/venues/1", (200, {"Name": "A"})),
            **route("/public/venues/2", (200, {"Name": "B"})),
        }
    )
    client = IbisApiClient(session, IbisAuth(session))

    async def both():
        return await asyncio.gather(client.validate_venue(1), client.validate_venue(2))

    assert asyncio.run(both()) == ["A", "B"]
    startkit = [c for c in session.calls if "startkit" in c["url"]]
    assert len(startkit) == 1


def test_get_competition_matches_filtrerar_lag():
    data = [
        {"MatchID": 1, "HomeTeamID": 111111, "AwayTeamID": 5, "MatchStatus": 2},
        {"MatchID": 2, "HomeTeamID": 7, "AwayTeamID": 8, "MatchStatus": 2},
    ]
    session = FakeSession(route("/public/competitions/900001/matches", (200, data)))
    client = make_client(session)

    result = asyncio.run(client.get_competition_matches({900001}, 111111))

    assert [m.match_id for m in result] == [1]
    assert not [c for c in session.calls if "livematches" in c["url"]]


def test_ogiltig_json_provas_igen(monkeypatch):
    """200 med HTML (t.ex. från en proxy) räknas som tillfälligt fel."""
    monkeypatch.setattr(api_module, "TRANSIENT_BACKOFF", 0)
    session = FakeSession(
        route(
            "/public/venues/222222",
            (200, "<html>Bad gateway</html>"),
            (200, {"Name": "Hallen"}),
        )
    )
    client = make_client(session)
    assert asyncio.run(client.validate_venue(222222)) == "Hallen"
    assert client.stats.retries == 1


def test_ogiltig_json_ger_api_fel(monkeypatch):
    monkeypatch.setattr(api_module, "TRANSIENT_BACKOFF", 0)
    session = FakeSession(route("/public/venues/222222", (200, "<html></html>")))
    client = make_client(session)
    with pytest.raises(IbisApiError):
        asyncio.run(client.validate_venue(222222))


def _jwt(claims: dict[str, Any]) -> str:
    import base64

    def part(data: dict[str, Any]) -> str:
        raw = json.dumps(data).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part(claims)}.sig"


def test_token_expiry_fran_exp_claim():
    from custom_components.innebandy.auth import token_expiry

    now = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    exp = now + timedelta(minutes=15)
    assert token_expiry(_jwt({"exp": exp.timestamp()}), now) == exp
    # Saknat, passerat eller orimligt exp ger standardlivslängden.
    default = now + timedelta(minutes=28)
    assert token_expiry("inte-ett-jwt", now) == default
    assert token_expiry(_jwt({"sub": "x"}), now) == default
    assert (
        token_expiry(_jwt({"exp": (now - timedelta(minutes=1)).timestamp()}), now)
        == default
    )
    assert (
        token_expiry(_jwt({"exp": (now + timedelta(days=2)).timestamp()}), now)
        == default
    )


def test_request_401_utan_signature_refresh_text_fornyar_anda():
    session = FakeSession(
        {
            **route(
                "/public/venues/222222",
                (401, '{"Error":"token_expired"}'),
                (200, {"Name": "Hallen"}),
            ),
            **route("/auth/startkit", (200, {"accessToken": "ny-token"})),
            **route("/auth/handshake", (200, {"ss": "ss-key2", "st": 0, "vf": False})),
        }
    )
    client = make_client(session)

    assert asyncio.run(client.validate_venue(222222)) == "Hallen"
    assert client.stats.signature_refreshes == 1


def test_request_401_igen_efter_fornyelse_ger_upp():
    session = FakeSession(
        {
            **route("/public/venues/222222", (401, "nej")),
            **route("/auth/startkit", (200, {"accessToken": "ny-token"})),
            **route("/auth/handshake", (200, {"ss": "ss-key2", "st": 0, "vf": False})),
        }
    )
    client = make_client(session)

    with pytest.raises(IbisApiError) as exc:
        asyncio.run(client.validate_venue(222222))
    assert exc.value.status == 401
    assert client.stats.signature_refreshes == 1


def test_fornyelse_tar_inte_ett_omforsok(monkeypatch):
    monkeypatch.setattr(api_module, "TRANSIENT_BACKOFF", 0)
    session = FakeSession(
        {
            **route(
                "/public/venues/222222",
                (401, '{"Error":"signature_refresh"}'),
                *[(503, "")] * api_module.TRANSIENT_RETRIES,
                (200, {"Name": "Hallen"}),
            ),
            **route("/auth/startkit", (200, {"accessToken": "ny-token"})),
            **route("/auth/handshake", (200, {"ss": "ss-key2", "st": 0, "vf": False})),
        }
    )
    client = make_client(session)

    assert asyncio.run(client.validate_venue(222222)) == "Hallen"
    assert client.stats.retries == api_module.TRANSIENT_RETRIES


def test_404_cachas_inte():
    session = FakeSession(
        route("/public/venues/222222", (404, ""), (200, {"Name": "Hallen"}))
    )
    client = make_client(session)

    assert asyncio.run(client.validate_venue(222222)) is None
    assert asyncio.run(client.validate_venue(222222)) == "Hallen"
    assert len(session.calls) == 2


def test_handshake_fel_raknas_och_nollstalls():
    session = FakeSession(
        {
            **route("/auth/startkit", (200, {"accessToken": "ny-token"})),
            **route(
                "/auth/handshake",
                (503, "nere"),
                (503, "nere"),
                (200, {"ss": "ss-key", "st": 0, "vf": False}),
            ),
        }
    )
    auth = IbisAuth(session)

    asyncio.run(auth.refresh())
    asyncio.run(auth.refresh())
    assert auth.handshake_failures == 2
    asyncio.run(auth.refresh())
    assert auth.handshake_failures == 0
