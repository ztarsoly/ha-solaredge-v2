"""Set up a site by signing in to SolarEdge.

SolarEdge's redirect reportedly carries no OAuth `state`, so Home Assistant's own
callback cannot be used: the user pastes the address they were sent back to.
"""

import logging
import secrets
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_NAME
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import LocalOAuth2ImplementationWithPkce

from .api import ApiError, AuthError, SolarEdgeClient, request_token
from .const import (
    AUTHORIZE_URL,
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_DEVICES,
    CONF_INSTALLATION_DATE,
    CONF_REDIRECT_URI,
    CONF_RESPONSE_URL,
    CONF_SITE_ID,
    CONF_TOKEN,
    DEFAULT_REDIRECT_URI,
    DOMAIN,
    FALLBACK_INSTALLATION_DATE,
    SCOPE,
)

_LOGGER = logging.getLogger(__name__)

USER_SCHEMA = vol.Schema(
    {
        # No default; Optional so that an empty name gets its own message.
        vol.Optional(CONF_NAME): str,
        vol.Required(CONF_CLIENT_ID): str,
        vol.Required(CONF_CLIENT_SECRET): str,
        vol.Required(CONF_REDIRECT_URI, default=DEFAULT_REDIRECT_URI): str,
    }
)
AUTH_SCHEMA = vol.Schema(
    {vol.Required(CONF_RESPONSE_URL): str, vol.Optional(CONF_SITE_ID): str}
)


class SolarEdgeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Ask for the app's credentials, then for the sign-in result."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._verifier = LocalOAuth2ImplementationWithPkce.generate_code_verifier()

    def _authorize_url(self) -> str:
        query = {
            "client_id": self._data[CONF_CLIENT_ID],
            "response_type": "code",
            "redirect_uri": self._data[CONF_REDIRECT_URI],
            "external_id": secrets.token_urlsafe(16),
            "code_challenge": LocalOAuth2ImplementationWithPkce.compute_code_challenge(
                self._verifier
            ),
            "code_challenge_method": "S256",
            "scope": SCOPE,
        }
        return f"{AUTHORIZE_URL}?{urlencode(query)}"

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for a name and the credentials of the developer app."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._data = {key: value.strip() for key, value in user_input.items()}
            if self._data.get(CONF_NAME):
                return await self.async_step_auth()
            errors[CONF_NAME] = "name_required"
        return self.async_show_form(
            step_id="user",
            # Keep what was typed when the form is shown again.
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Sign in again with the stored credentials."""
        self._data = dict(entry_data)
        return await self.async_step_auth()

    async def async_step_auth(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Exchange the pasted address for a token and read the site."""
        errors: dict[str, str] = {}
        if user_input is not None:
            query = parse_qs(urlsplit(user_input[CONF_RESPONSE_URL].strip()).query)
            code = query.get("code", [""])[0]
            site_id = (
                self._data.get(CONF_SITE_ID)
                or user_input.get(CONF_SITE_ID, "").strip()
                or query.get("site_id", [""])[0]
            )
            if not code:
                errors["base"] = "no_code"
            elif not site_id.isdigit():
                errors["base"] = "no_site_id"
            else:
                try:
                    return await self._async_finish(code, site_id)
                except AuthError:
                    errors["base"] = "invalid_auth"
                except ApiError as err:
                    _LOGGER.warning("SolarEdge setup failed: %s", err)
                    errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id="auth",
            data_schema=AUTH_SCHEMA,
            errors=errors,
            description_placeholders={"authorize_url": self._authorize_url()},
        )

    async def _async_finish(self, code: str, site_id: str) -> ConfigFlowResult:
        session = async_get_clientsession(self.hass)
        credentials = (self._data[CONF_CLIENT_ID], self._data[CONF_CLIENT_SECRET])
        grant = {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": self._verifier,
            "redirect_uri": self._data[CONF_REDIRECT_URI],
        }
        token = await request_token(session, *credentials, grant)
        client = SolarEdgeClient(session, credentials, token, lambda new: None)
        await self.async_set_unique_id(site_id)

        if self.source == "reauth":
            self._abort_if_unique_id_mismatch()
            await client.site(site_id)
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data_updates={CONF_TOKEN: client.token}
            )

        self._abort_if_unique_id_configured()
        site = await client.site(site_id)
        devices = await client.devices(site_id)
        return self.async_create_entry(
            # The site's own name is often its address, so the user chooses.
            title=self._data[CONF_NAME],
            data={
                **self._data,
                CONF_SITE_ID: site_id,
                CONF_INSTALLATION_DATE: site.get("installationDate")
                or FALLBACK_INSTALLATION_DATE,
                CONF_DEVICES: devices,
                CONF_TOKEN: client.token,
            },
        )
