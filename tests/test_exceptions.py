"""Tester för felklassning (tillfälligt/permanent) och avbrott."""

from __future__ import annotations

import asyncio

import pytest

from custom_components.innebandy.exceptions import (
    PERMANENT_RETRY_INTERVAL,
    TRANSIENT_RETRY_INTERVAL,
    IbisApiError,
    IbisAuthError,
    IbisConnectionError,
    raise_if_cancelled,
    retry_interval,
)


@pytest.mark.parametrize(
    ("status", "transient"),
    [(408, True), (429, True), (500, True), (503, True), (400, False), (403, False)],
)
def test_api_fel_klassas(status: int, transient: bool) -> None:
    assert IbisApiError(status, "").transient is transient


def test_ovriga_fel_klassas() -> None:
    assert IbisConnectionError("timeout").transient
    assert IbisAuthError("startkit HTTP 503", 503).transient
    assert not IbisAuthError("startkit saknar accessToken").transient


def test_retry_interval() -> None:
    day = 24 * 3600
    # Tillfälligt: snart, men aldrig senare än vanligt (t.ex. under match).
    assert retry_interval(IbisConnectionError("x"), day) == TRANSIENT_RETRY_INTERVAL
    assert retry_interval(IbisConnectionError("x"), 120) == 120
    # Permanent: minst en timme, men inte oftare än vanligt.
    assert retry_interval(IbisApiError(403, ""), 120) == PERMANENT_RETRY_INTERVAL
    assert retry_interval(IbisApiError(403, ""), day) == day


def test_raise_if_cancelled() -> None:
    raise_if_cancelled([1, IbisApiError(500, ""), None])  # vanliga fel passerar
    with pytest.raises(asyncio.CancelledError):
        raise_if_cancelled([1, asyncio.CancelledError()])
