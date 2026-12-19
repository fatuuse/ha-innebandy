"""Offline tests for keepalive and cookie rotation. Invented data only."""

from __future__ import annotations

import importlib
import json
import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
PKG = "vklass_under_test_keepalive"
_pkg = types.ModuleType(PKG)
_pkg.__path__ = [str(ROOT / "custom_components" / "vklass")]
sys.modules[PKG] = _pkg

api = importlib.import_module(f"{PKG}.api")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _fakeaio import FakeResp, FakeSession, run_tests


class ScoreboardSession(FakeSession):
    def __init__(self, text: str, cookie_value: str | None = None):
        super().__init__()
        self.text = text
        self._new_cookie = cookie_value

    def respond(self, method, url, **kw):
        if self._new_cookie is not None:
            self.cookie_jar.update_cookies({api.COOKIE_NAME: self._new_cookie})
        return FakeResp(status=200, text=self.text)


async def test_ping_hits_scoreboard_with_timestamp():
    session = ScoreboardSession(json.dumps({"notifications": 0, "messages": 0}))
    client = api.VklassClient(session, cookie="TEST-COOKIE")
    await client.ping()
    call = session.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == api.SCOREBOARD_URL
    assert call["params"]["_"].isdigit()
    assert int(call["params"]["_"]) > 1_700_000_000_000  # milliseconds since the epoch


async def test_non_json_response_means_the_session_expired():
    client = api.VklassClient(
        ScoreboardSession("<html>login</html>"), cookie="TEST-COOKIE"
    )
    try:
        await client.ping()
    except api.VklassAuthError:
        return
    raise AssertionError("expected VklassAuthError when the scoreboard returns HTML")


async def test_rotated_cookie_is_reported_to_the_owner():
    updates: list[str] = []
    session = ScoreboardSession(
        json.dumps({"notifications": 0, "messages": 0}), cookie_value="NEW-COOKIE"
    )
    client = api.VklassClient(
        session, cookie="OLD-COOKIE", on_cookie_update=updates.append
    )
    await client.ping()
    assert updates == ["NEW-COOKIE"]
    assert client._cookie == "NEW-COOKIE"


async def test_unchanged_cookie_is_not_reported():
    updates: list[str] = []
    session = ScoreboardSession(
        json.dumps({"notifications": 0, "messages": 0}), cookie_value="SAME-COOKIE"
    )
    client = api.VklassClient(
        session, cookie="SAME-COOKIE", on_cookie_update=updates.append
    )
    await client.ping()
    assert updates == []


if __name__ == "__main__":
    run_tests(globals())
