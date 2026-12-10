"""Shared fakes: a SolarEdge server, a Home Assistant and a config entry."""

import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

SITE = "123456"
INTEGRATION = "custom_components.solaredge_v2"
ENTRY_DATA: dict[str, Any] = {
    "client_id": "id",
    "client_secret": "hush-hush",
    "redirect_uri": "https://my.home-assistant.io/redirect/oauth",
    "site_id": SITE,
    "installation_date": "2020-01-01T00:00:00Z",
    "devices": [{"type": "INVERTER", "model": "SE7600", "serialNumber": "7F-1"}],
    "token": {"access_token": "a1", "refresh_token": "r1", "expires_at": 4_000_000_000},
}


class FakeResponse:
    """One answer of the server."""

    def __init__(self, body: Any = None, status: int = 200, headers: dict | None = None) -> None:
        self.status = status
        self.headers = headers or {}
        self._body = body

    async def json(self) -> Any:
        """Return the body."""
        return self._body

    async def __aenter__(self) -> "FakeResponse":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


class FakeSession:
    """Answers requests in order; an exception in the list is raised."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, str, dict]] = []

    def _next(self, method: str, url: str, kwargs: dict) -> FakeResponse:
        self.calls.append((method, url, kwargs))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        """Answer a GET."""
        return self._next("GET", url, kwargs)

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        """Answer a POST."""
        return self._next("POST", url, kwargs)


def token_answer(**extra: Any) -> FakeResponse:
    """A successful token response."""
    return FakeResponse({"access_token": "a2", "refresh_token": "r2", **extra})


def overview(total: float = 1000, unit: str = "WH") -> FakeResponse:
    """A site overview response."""
    return FakeResponse({"production": {"total": total, "unit": unit}})


def fresh_token() -> dict[str, Any]:
    """A token that does not expire during a test."""
    return {"access_token": "a1", "refresh_token": "r1", "expires_at": time.time() + 3600}


@pytest.fixture
def entry() -> MagicMock:
    """A config entry of one site."""
    config_entry = MagicMock()
    config_entry.entry_id = "entry"
    config_entry.title = "Home"
    config_entry.data = dict(ENTRY_DATA)
    config_entry.pref_disable_polling = False
    return config_entry


@pytest.fixture
def hass() -> MagicMock:
    """A mocked Home Assistant."""
    mock = MagicMock()
    mock.config_entries.async_forward_entry_setups = AsyncMock()
    mock.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    return mock
