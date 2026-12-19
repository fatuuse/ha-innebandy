"""Offline tests for cookie and password sessions. Invented data only."""

from __future__ import annotations

import importlib
import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
PKG = "vklass_under_test_auth"
_pkg = types.ModuleType(PKG)
_pkg.__path__ = [str(ROOT / "custom_components" / "vklass")]
sys.modules[PKG] = _pkg

api = importlib.import_module(f"{PKG}.api")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _fakeaio import FakeResp, FakeSession, run_tests


class NoNetwork(FakeSession):
    def request(self, *a, **k):
        raise AssertionError("network used")


class Redirecting(FakeSession):
    """Every request is redirected to the login page, as an expired session would be."""

    def respond(self, method, url, **kw):
        return FakeResp(status=302, text="")


def test_cookie_is_stored_for_the_vklass_domain():
    client = api.VklassClient(FakeSession(), cookie="TEST-COOKIE")
    assert (
        client._session.cookie_jar.filter_cookies()[api.COOKIE_NAME].value
        == "TEST-COOKIE"
    )


async def test_cookie_session_never_logs_in_over_the_network():
    client = api.VklassClient(NoNetwork(), cookie="TEST-COOKIE")
    await client.ensure_login()
    await client.login()


async def test_expired_cookie_raises_auth_error_not_connection_error():
    client = api.VklassClient(Redirecting(), cookie="TEST-COOKIE")
    try:
        await client.get_children()
    except api.VklassAuthError:
        return
    raise AssertionError("expected VklassAuthError for an expired cookie")


def test_client_for_data_picks_the_right_login():
    cookie_client = api.client_for_data(
        FakeSession(), {"auth_method": "cookie", "cookie": "TEST-COOKIE"}
    )
    assert cookie_client._cookie == "TEST-COOKIE"
    password_client = api.client_for_data(
        FakeSession(), {"username": "test-user", "password": "test-pass"}
    )
    assert password_client._username == "test-user"
    assert password_client._cookie is None


if __name__ == "__main__":
    run_tests(globals())
