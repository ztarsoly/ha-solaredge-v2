"""Client of SolarEdge's Monitoring API v2 with OAuth2 Site Access.

SolarEdge's own documentation could not be read while writing this: the paths,
parameters and response fields follow third-party clients and are unverified.
"""

import asyncio
import base64
import time
from collections.abc import Callable
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout

from .const import API_BASE, TOKEN_URL

TIMEOUT = ClientTimeout(total=30)
# Refresh this long before the access token expires.
EXPIRY_MARGIN_S = 60


class ApiError(Exception):
    """The request failed or the answer was not understood."""


class RefusedError(ApiError):
    """SolarEdge refused the request; asking again now would not help."""


class AuthError(RefusedError):
    """SolarEdge rejected the credentials."""


class CreditLimitError(RefusedError):
    """The billing cycle's credits are used up."""


async def _read(response: Any) -> Any:
    """Return the JSON body of a successful response, else raise."""
    if response.status in (401, 403):
        raise AuthError(f"HTTP {response.status}")
    # Both limits answer 429. With calls left in this minute it is the credits,
    # which only come back with the next billing cycle.
    if response.status == 429 and response.headers.get("x-ratelimit-remaining-minute", "0") != "0":
        raise CreditLimitError("monthly credit limit reached")
    # A timeout and a rate limit pass by themselves; other 4xx answers don't.
    if 400 <= response.status < 500 and response.status not in (408, 429):
        raise RefusedError(f"HTTP {response.status}")
    if response.status != 200:
        raise ApiError(f"HTTP {response.status}")
    return await response.json()


async def request_token(
    session: ClientSession, client_id: str, client_secret: str, grant: dict[str, str]
) -> dict[str, Any]:
    """Exchange a code or a refresh token for a new token.

    The credentials go in the JSON body; if that is refused, HTTP Basic is tried.
    """
    basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    attempts: tuple[dict[str, Any], ...] = (
        {"json": {**grant, "client_id": client_id, "client_secret": client_secret}},
        {"json": grant, "headers": {"Authorization": f"Basic {basic}"}},
    )
    status = 0
    try:
        for kwargs in attempts:
            async with session.post(TOKEN_URL, timeout=TIMEOUT, **kwargs) as response:
                status = response.status
                if status in (400, 401, 403):
                    continue
                body = await _read(response)
            return {
                "access_token": body["access_token"],
                # A refresh token is replaced on every use; keep the old one if
                # none is sent.
                "refresh_token": body.get("refresh_token") or grant.get("refresh_token", ""),
                "expires_at": time.time() + float(body.get("expires_in", 3600)),
            }
    except (ClientError, TimeoutError, KeyError, TypeError, ValueError) as err:
        raise ApiError(f"token request failed: {type(err).__name__}") from err
    raise AuthError(f"token refused: HTTP {status}")


class SolarEdgeClient:
    """Requests of one site, keeping the token fresh."""

    def __init__(
        self,
        session: ClientSession,
        credentials: tuple[str, str],
        token: dict[str, Any],
        on_token: Callable[[dict[str, Any]], None],
    ) -> None:
        self._session = session
        self._credentials = credentials
        self.token = token
        self._on_token = on_token
        self._lock = asyncio.Lock()

    async def _access_token(self, rejected: str | None = None) -> str:
        """Return a usable access token, refreshing it if needed."""
        async with self._lock:
            token = self.token
            if token["access_token"] == rejected or (
                token["expires_at"] - EXPIRY_MARGIN_S <= time.time()
            ):
                self.token = await request_token(
                    self._session,
                    *self._credentials,
                    {"grant_type": "refresh_token", "refresh_token": token["refresh_token"]},
                )
                # Store it at once: the old refresh token no longer works.
                self._on_token(self.token)
            return self.token["access_token"]

    async def _get(self, path: str, params: dict[str, str] | None = None) -> Any:
        access = await self._access_token()
        for retry in (True, False):
            headers = {"Authorization": f"Bearer {access}", "Accept": "application/json"}
            try:
                async with self._session.get(
                    f"{API_BASE}{path}", params=params, headers=headers, timeout=TIMEOUT
                ) as response:
                    if response.status != 401 or not retry:
                        return await _read(response)
            except (ClientError, TimeoutError, ValueError) as err:
                raise ApiError(f"request failed: {type(err).__name__}") from err
            access = await self._access_token(rejected=access)
        raise AuthError("unreachable")  # pragma: no cover

    async def site(self, site_id: str) -> dict[str, Any]:
        """Details of the site."""
        body = await self._get(f"/sites/{site_id}")
        if not isinstance(body, dict):
            raise ApiError("unexpected site response")
        return body.get("site", body)

    async def devices(self, site_id: str) -> list[dict[str, Any]]:
        """The inventory of the site."""
        return _as_list(await self._get(f"/sites/{site_id}/devices"), "devices")

    async def alerts(self, site_id: str) -> int:
        """Number of open alerts."""
        body = await self._get(f"/sites/{site_id}/alerts", {"only-open": "true"})
        return len(_as_list(body, "alerts"))

    async def overview(self, site_id: str, start: str, end: str) -> Any:
        """Production and consumption between `start` and `end`."""
        return await self._get(f"/sites/{site_id}/overview", {"from": start, "to": end})

    async def credits(self) -> Any:
        """The account's credit balance; the request costs no credit."""
        return await self._get("/accounts/credits")

    async def get(self, site_id: str, path: str, params: dict[str, str] | None = None) -> Any:
        """Any other request of the site; `path` is "" for the site itself."""
        return await self._get(f"/sites/{site_id}{path}", params)


def _as_list(body: Any, key: str) -> list[Any]:
    """Accept a bare list or a list wrapped in an object."""
    if isinstance(body, dict):
        body = next((body[k] for k in (key, "data", "items") if k in body), None)
    if not isinstance(body, list):
        raise ApiError(f"unexpected {key} response")
    return body
