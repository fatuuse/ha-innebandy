"""Regression tests for bugs found in real use. Invented data only."""

from __future__ import annotations

import importlib
import json
import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
INTEGRATION = ROOT / "custom_components" / "vklass"
PKG = "vklass_under_test_regressions"
_pkg = types.ModuleType(PKG)
_pkg.__path__ = [str(INTEGRATION)]
sys.modules[PKG] = _pkg

api = importlib.import_module(f"{PKG}.api")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _fakeaio import FakeResp, FakeSession, run_tests


def test_discovered_is_initialised_in_the_coordinator_constructor():
    """The coordinator must set _discovered in __init__, not somewhere it only runs later."""
    source = (INTEGRATION / "coordinator.py").read_text()
    init_body = source[
        source.index("    def __init__(self, hass") : source.index(
            "    def _on_cookie_update"
        )
    ]
    assert "self._discovered" in init_body


async def test_client_builds_with_a_read_only_session_headers_and_sends_user_agent():
    """aiohttp session.headers is read-only; the User-Agent must go on each request instead."""
    session = FakeSession(lambda method, url, **kw: FakeResp(200, "ok"))
    client = api.VklassClient(session, "test-user", "test-pass")
    await client._fetch_raw(
        "GET", "https://example.invalid/", headers={"Accept": "text/html"}
    )
    sent = session.calls[0]["headers"]
    assert sent["User-Agent"] == api.USER_AGENT
    assert sent["Accept"] == "text/html"


async def test_password_login_starts_from_an_empty_cookie_jar():
    class Session(FakeSession):
        def respond(self, method, url, **kw):
            raise api.VklassConnectionError("stop after the cookie check")

    session = Session()
    client = api.VklassClient(session, "test-user", "test-pass")
    try:
        await client.login()
    except api.VklassConnectionError:
        pass
    assert session.cookie_jar.cleared is True


def test_every_user_visible_label_exists_in_both_languages():
    for path in ["translations/en.json", "translations/sv.json"]:
        data = json.loads((INTEGRATION / path).read_text())
        assert data["config"]["step"]["user"]["data"]["auth_method"]
        for section in (
            data["config"]["step"]["settings"]["data"],
            data["options"]["step"]["init"]["data"],
        ):
            assert section["calendar_categories"]
            assert section["hide_multiday_all_day"]


if __name__ == "__main__":
    run_tests(globals())
