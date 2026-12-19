"""School id discovery must never sign in again. Invented data only."""

from __future__ import annotations

import importlib
import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
PKG = "vklass_under_test_discovery"
_pkg = types.ModuleType(PKG)
_pkg.__path__ = [str(ROOT / "custom_components" / "vklass")]
sys.modules[PKG] = _pkg

api = importlib.import_module(f"{PKG}.api")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _fakeaio import FakeResp, FakeSession, run_tests


class ForbiddenSession(FakeSession):
    """Every request is refused with 403, as Vklass does for the courses page without a school id."""

    def respond(self, method, url, **kw):
        return FakeResp(status=403, text="")


def _study_page(selected: str, others: list[str]) -> str:
    options = [
        f'<option class="" value="{selected}" selected="selected">Test school A</option>'
    ]
    options += [f'<option class="" value="{v}">Test school B</option>' for v in others]
    return (
        '<label>Skola</label><select id="SchoolId" class="mdc-select__native-control">'
        '<option value="">--- Välj ---</option>' + "".join(options) + "</select>"
    )


async def test_discovery_on_403_returns_empty_and_does_not_sign_in_again():
    session = ForbiddenSession()
    client = api.VklassClient(session, "test-user", "test-pass")
    assert await client.discover_school_ids(111111) == []
    urls = [c["url"] for c in session.calls]
    assert all(
        api.LOGIN_SIGNIN not in url and api.LOGIN_PAGE not in url for url in urls
    )


async def test_discovery_reads_the_school_selector_and_puts_the_selected_school_first():
    class Page(FakeSession):
        def respond(self, method, url, **kw):
            return FakeResp(status=200, text=_study_page("444444", ["555555"]))

    client = api.VklassClient(Page(), "test-user", "test-pass")
    assert await client.discover_school_ids(111111) == [444444, 555555]


async def test_no_school_selector_gives_an_empty_list():
    class Page(FakeSession):
        def respond(self, method, url, **kw):
            return FakeResp(status=200, text="<html>no selector</html>")

    client = api.VklassClient(Page(), "test-user", "test-pass")
    assert await client.discover_school_ids(111111) == []


if __name__ == "__main__":
    run_tests(globals())
