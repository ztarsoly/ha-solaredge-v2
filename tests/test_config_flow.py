"""Tests for the config flow."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest

from homeassistant.data_entry_flow import AbortFlow, FlowResultType

from custom_components.solaredge_v2.config_flow import SolarEdgeConfigFlow

from .conftest import (
    ENTRY_DATA,
    INTEGRATION,
    SITE,
    FakeResponse,
    FakeSession,
    token_answer,
)

CREDENTIALS = {
    "name": " Home ",
    "client_id": " id ",
    "client_secret": "secret",
    "redirect_uri": "https://my.home-assistant.io/redirect/oauth",
}
ADDRESS = f"https://my.home-assistant.io/redirect/oauth?code=c&site_id={SITE}"


def answers() -> list[FakeResponse]:
    """Token, site and devices of a successful setup."""
    return [
        token_answer(),
        FakeResponse({"name": "Home", "installationDate": "2020-01-01T00:00:00Z"}),
        FakeResponse([{"type": "INVERTER"}]),
    ]


@pytest.fixture
def flow() -> Generator[SolarEdgeConfigFlow]:
    """A flow on a mocked Home Assistant."""
    config_flow = SolarEdgeConfigFlow()
    config_flow.hass = MagicMock()
    config_flow.context = {"source": "user"}
    config_flow.async_set_unique_id = AsyncMock()
    config_flow._abort_if_unique_id_configured = MagicMock()  # pylint: disable=protected-access
    with patch(f"{INTEGRATION}.config_flow.async_get_clientsession") as session:
        config_flow.session = session
        yield config_flow


def serve(flow: SolarEdgeConfigFlow, *replies) -> FakeSession:
    """Let the flow talk to a fake server."""
    session = FakeSession(*replies)
    flow.session.return_value = session
    return session


async def test_full_setup(flow) -> None:
    """Credentials, sign-in link, pasted address, entry."""
    session = serve(flow, *answers())
    assert (await flow.async_step_user())["step_id"] == "user"
    form = await flow.async_step_user(dict(CREDENTIALS))
    assert form["step_id"] == "auth"
    query = parse_qs(urlsplit(form["description_placeholders"]["authorize_url"]).query)
    assert query["client_id"] == ["id"] and query["scope"] == ["SITE_DATA DEVICE_DATA"]
    assert query["code_challenge_method"] == ["S256"]

    result = await flow.async_step_auth({"response_url": ADDRESS})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Home"
    assert result["data"]["site_id"] == SITE
    assert result["data"]["token"]["refresh_token"] == "r2"
    assert result["data"]["devices"] == [{"type": "INVERTER"}]
    sent = session.calls[0][2]["json"]
    assert sent["code"] == "c" and sent["code_verifier"] and "refresh_token" not in sent


async def test_site_id_can_be_typed_and_defaults_are_used(flow) -> None:
    """Without site_id in the address the field is used."""
    serve(flow, token_answer(), FakeResponse({}), FakeResponse([]))
    await flow.async_step_user(dict(CREDENTIALS))
    result = await flow.async_step_auth({"response_url": "https://x/?code=c", "site_id": "7"})
    assert result["title"] == "Home"
    assert result["data"]["installation_date"].startswith("2006")


@pytest.mark.parametrize(
    ("address", "replies", "error"),
    [
        ("https://x/?error=denied", [], "no_code"),
        ("https://x/?code=c", [], "no_site_id"),
        (ADDRESS, [FakeResponse(status=401), FakeResponse(status=401)], "invalid_auth"),
        (ADDRESS, [FakeResponse(status=500)], "cannot_connect"),
    ],
)
async def test_errors(flow, address: str, replies: list, error: str) -> None:
    """Each problem is shown on the form."""
    serve(flow, *replies)
    await flow.async_step_user(dict(CREDENTIALS))
    result = await flow.async_step_auth({"response_url": address})
    assert result["errors"] == {"base": error}


async def test_reauth_updates_the_token(flow) -> None:
    """Signing in again keeps the entry and stores the new token."""
    flow.context = {"source": "reauth", "entry_id": "entry"}
    flow._abort_if_unique_id_mismatch = MagicMock()  # pylint: disable=protected-access
    flow._get_reauth_entry = MagicMock()  # pylint: disable=protected-access
    flow.async_update_reload_and_abort = MagicMock(return_value={"type": "abort"})
    serve(flow, token_answer(), FakeResponse({}))
    assert (await flow.async_step_reauth(ENTRY_DATA))["step_id"] == "auth"
    await flow.async_step_auth({"response_url": "https://x/?code=c"})
    updates = flow.async_update_reload_and_abort.call_args.kwargs["data_updates"]
    assert updates["token"]["access_token"] == "a2"


async def test_site_twice_is_refused(flow) -> None:
    """The same site cannot be added again."""
    flow._abort_if_unique_id_configured.side_effect = AbortFlow("already_configured")  # pylint: disable=protected-access
    serve(flow, token_answer())
    await flow.async_step_user(dict(CREDENTIALS))
    with pytest.raises(AbortFlow):
        await flow.async_step_auth({"response_url": ADDRESS})


async def test_a_name_is_required(flow) -> None:
    """There is no default; what was typed stays in the form."""
    first = await flow.async_step_user()
    name = next(key for key in first["data_schema"].schema if key == "name")
    assert not name.description
    result = await flow.async_step_user({**CREDENTIALS, "name": "  "})
    assert result["step_id"] == "user"
    assert result["errors"] == {"name": "name_required"}
    typed = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description
    }
    assert typed["client_secret"] == "secret"
