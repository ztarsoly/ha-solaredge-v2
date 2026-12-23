"""Tests for the API client."""

import time

from aiohttp import ClientError
import pytest

from custom_components.solaredge_v2.api import (
    ApiError,
    AuthError,
    CreditLimitError,
    RefusedError,
    SolarEdgeClient,
    request_token,
)

from .conftest import SITE, FakeResponse, FakeSession, fresh_token, overview, token_answer

GRANT = {"grant_type": "authorization_code", "code": "c"}


def client(session: FakeSession, token: dict | None = None, saved: list | None = None):
    """A client on the fake server."""
    store = [] if saved is None else saved
    return SolarEdgeClient(session, ("id", "secret"), token or fresh_token(), store.append)


async def test_token_with_credentials_in_the_body() -> None:
    """The code is sent as JSON together with the app's credentials."""
    session = FakeSession(token_answer(expires_in=100))
    token = await request_token(session, "id", "secret", GRANT)
    assert token["access_token"] == "a2" and token["refresh_token"] == "r2"
    assert 90 < token["expires_at"] - time.time() <= 100
    assert session.calls[0][2]["json"] == {**GRANT, "client_id": "id", "client_secret": "secret"}


async def test_token_falls_back_to_basic_auth() -> None:
    """A refused body is retried with HTTP Basic."""
    session = FakeSession(FakeResponse(status=401), FakeResponse({"access_token": "x"}))
    token = await request_token(session, "id", "secret", GRANT)
    assert token["refresh_token"] == ""
    assert session.calls[1][2]["headers"] == {"Authorization": "Basic aWQ6c2VjcmV0"}
    assert session.calls[1][2]["json"] == GRANT


@pytest.mark.parametrize(
    ("answers", "error"),
    [
        ([FakeResponse(status=400), FakeResponse(status=403)], AuthError),
        ([FakeResponse(status=429)], ApiError),
        ([FakeResponse({})], ApiError),
        ([ClientError()], ApiError),
    ],
)
async def test_token_errors(answers: list, error: type[Exception]) -> None:
    """Each failure has its own exception."""
    with pytest.raises(error):
        await request_token(FakeSession(*answers), "id", "secret", GRANT)


async def test_expired_token_is_refreshed_and_stored() -> None:
    """The new token is saved before it is used."""
    saved: list = []
    session = FakeSession(token_answer(), overview())
    api = client(session, {**fresh_token(), "expires_at": 0}, saved)
    assert await api.overview(SITE, "s", "e")
    assert saved[0]["refresh_token"] == "r2"
    assert session.calls[1][2]["headers"]["Authorization"] == "Bearer a2"
    assert session.calls[1][2]["params"] == {"from": "s", "to": "e"}


async def test_rejected_token_is_refreshed_once() -> None:
    """A 401 leads to one refresh; a second one is an error."""
    session = FakeSession(FakeResponse(status=401), token_answer(), overview(2, "kWh"))
    assert await client(session).overview(SITE, "s", "e")
    session = FakeSession(FakeResponse(status=401), token_answer(), FakeResponse(status=401))
    with pytest.raises(AuthError):
        await client(session).overview(SITE, "s", "e")


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (FakeResponse(status=500), ApiError),
        (FakeResponse(status=403), AuthError),
        (FakeResponse(status=429), ApiError),
        (FakeResponse(status=404), RefusedError),
        (TimeoutError(), ApiError),
    ],
)
async def test_request_errors(answer, error: type[Exception]) -> None:
    """Bad statuses, no connection and unknown bodies are errors."""
    with pytest.raises(error):
        await client(FakeSession(answer)).overview(SITE, "s", "e")


@pytest.mark.parametrize(
    ("headers", "credits_gone"),
    [({"x-ratelimit-remaining-minute": "7"}, True), ({"x-ratelimit-remaining-minute": "0"}, False)],
)
async def test_the_two_limits(headers: dict, credits_gone: bool) -> None:
    """Used-up credits are a refusal; too many calls a minute are not."""
    with pytest.raises(ApiError) as caught:
        await client(FakeSession(FakeResponse(status=429, headers=headers))).alerts(SITE)
    assert isinstance(caught.value, CreditLimitError) is credits_gone
    assert isinstance(caught.value, RefusedError) is credits_gone


async def test_credit_balance() -> None:
    """The balance belongs to the account, not to a site."""
    session = FakeSession(FakeResponse({"consumed": 1}))
    assert await client(session).credits() == {"consumed": 1}
    assert session.calls[0][1].endswith("/v2/accounts/credits")


async def test_other_requests() -> None:
    """The site itself and its sub-paths are read as they are."""
    session = FakeSession(FakeResponse({"a": 1}))
    assert await client(session).get(SITE, "/energy", {"resolution": "MONTH"}) == {"a": 1}
    assert session.calls[0][1].endswith(f"/sites/{SITE}/energy")


async def test_site_devices_and_alerts() -> None:
    """Wrapped and bare answers are both read."""
    session = FakeSession(
        FakeResponse({"site": {"name": "Home"}}),
        FakeResponse([{"type": "INVERTER"}]),
        FakeResponse({"alerts": [{}, {}]}),
    )
    api = client(session)
    assert await api.site(SITE) == {"name": "Home"}
    assert await api.devices(SITE) == [{"type": "INVERTER"}]
    assert await api.alerts(SITE) == 2


async def test_unknown_shapes_are_errors() -> None:
    """A list or object that is not recognised is not guessed at."""
    with pytest.raises(ApiError):
        await client(FakeSession(FakeResponse([]))).site(SITE)
    with pytest.raises(ApiError):
        await client(FakeSession(FakeResponse({"other": []}))).devices(SITE)


@pytest.mark.parametrize("status", [408, 429, 500])
async def test_errors_worth_retrying_are_not_refusals(status: int) -> None:
    """Only the other 4xx answers are refusals."""
    with pytest.raises(ApiError) as caught:
        await client(FakeSession(FakeResponse(status=status))).alerts(SITE)
    assert not isinstance(caught.value, RefusedError)
