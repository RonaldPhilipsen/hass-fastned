"""Tests for the totals of the past sessions."""

import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.fastned.const import DOMAIN
from custom_components.fastned.models import PastSession, parse_history

if TYPE_CHECKING:
    from freezegun.api import FrozenDateTimeFactory
    from homeassistant.core import HomeAssistant
    from yarl import URL

BASE = "https://mobile.api.fastned.nl/bff"
SESSION_URL = f"{BASE}/v1/sessions/active"
HISTORY_URL = f"{BASE}/v1/sessions/history"

CHARGED_TODAY = "sensor.fastned_account_charged_today"
CHARGED_YEAR = "sensor.fastned_account_charged_this_year"
SPENT_TODAY = "sensor.fastned_account_spent_today"
SPENT_YEAR = "sensor.fastned_account_spent_this_year"
TOTALS = (CHARGED_TODAY, SPENT_TODAY, CHARGED_YEAR, SPENT_YEAR)

# Noon in Amsterdam.
NOW = datetime(2026, 7, 15, 10, tzinfo=UTC)


def past(
    started: str, kwh: Any = 10.0, cents: Any = 700, currency: Any = "EUR"
) -> dict[str, Any]:
    """Return a session of the history. Its start is its id."""
    return {
        "id": started,
        "createdAt": started,
        "kwhDelivered": kwh,
        "revenue": None
        if cents is None
        else {"amountWithTaxMinorUnits": cents, "currency": currency},
        "location": {"name": "Hellevliet"},
    }


class Server:
    """A mocked server that sends the history in pages."""

    def __init__(self, mock: AiohttpClientMocker) -> None:
        """Start with one page and no active session."""
        self.pages: list[list[Any]] = [[]]
        self.queries: list[dict[str, str]] = []
        self.failure: dict[str, Any] | None = None
        self.active: dict[str, Any] | None = None
        mock.get(HISTORY_URL, side_effect=self._history)
        mock.get(SESSION_URL, side_effect=self._session)

    async def _history(self, method: str, url: URL, data: Any) -> Any:
        """Reply with the page of the cursor."""
        self.queries.append(dict(url.query))
        if self.failure is not None:
            return AiohttpClientMockResponse(method, url, **self.failure)
        number = int(url.query.get("cursor", 0))
        more = number + 1 < len(self.pages)
        reply = {"sessions": self.pages[number], "hasMore": more}
        # The server can send a cursor on the last page too.
        return AiohttpClientMockResponse(
            method, url, json=reply | {"cursor": str(number + 1)}
        )

    async def _session(self, method: str, url: URL, data: Any) -> Any:
        """Reply with the active session."""
        return AiohttpClientMockResponse(method, url, json={"session": self.active})


@pytest.fixture
async def server(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> Server:
    """Return the mocked server, in summer in Amsterdam."""
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to(NOW)
    return Server(aioclient_mock)


@pytest.fixture
def entry(hass: HomeAssistant, server: Server) -> MockConfigEntry:
    """Add an account entry with a token that stays valid."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Fastned account",
        unique_id="account_1",
        data={
            "tokens": {
                "access_token": "access",
                "id_token": "id",
                "refresh_token": "refresh",
                "expires_at": time.time() + 400 * 86400,
                "device_key": None,
            }
        },
    )
    entry.add_to_hass(hass)
    return entry


async def set_up(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the account entry."""
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def go_to(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, moment: datetime
) -> None:
    """Go to a moment."""
    freezer.move_to(moment)
    async_fire_time_changed(hass, moment)
    await hass.async_block_till_done(wait_background_tasks=True)


def states(hass: HomeAssistant) -> list[str]:
    """Return the totals: charged and spent today, charged and spent this year."""
    found = [hass.states.get(entity_id) for entity_id in TOTALS]
    return [state.state for state in found if state is not None]


async def test_totals(hass, server, entry):
    server.pages = [
        [
            past("2026-07-15T09:00:00Z", 20.5, 1579),
            past("2026-07-15T06:00:00Z", 10.1, 778),
            past("2026-07-14T10:00:00Z", 30, 2310),
            past("2025-12-30T10:00:00Z", 50, 3850),
        ]
    ]
    await set_up(hass, entry)

    assert states(hass) == ["30.6", "23.57", "60.6", "46.67"]


async def test_no_sessions_is_zero(hass, server, entry):
    await set_up(hass, entry)

    assert [float(state) for state in states(hass)] == [0, 0, 0, 0]


async def test_attributes(hass, server, entry):
    server.pages = [
        [past("2026-07-15T09:00:00Z"), past("2026-07-15T08:00:00Z", None, None)]
    ]
    await set_up(hass, entry)

    assert hass.states.get(SPENT_TODAY).attributes == {
        "friendly_name": "Fastned account Spent today",
        "device_class": "monetary",
        "unit_of_measurement": "EUR",
        "state_class": "total",
        "last_reset": "2026-07-15T00:00:00+02:00",
        "sessions": 2,
        "sessions_without_cost": 1,
        "other_currencies": {},
    }
    assert hass.states.get(CHARGED_YEAR).attributes == {
        "friendly_name": "Fastned account Charged this year",
        "device_class": "energy",
        "unit_of_measurement": "kWh",
        "state_class": "total",
        # In winter, the time in Amsterdam is one hour closer to UTC.
        "last_reset": "2026-01-01T00:00:00+01:00",
        "sessions": 2,
        "sessions_without_cost": 1,
    }


async def test_periods_follow_the_local_time(hass, server, entry):
    server.pages = [
        [
            past("2026-07-14T22:00:00Z", 1),
            past("2026-07-14T21:59:59Z", 2),
            past("2025-12-31T23:00:00Z", 4),
            past("2025-12-31T22:59:59Z", 8),
        ]
    ]
    await set_up(hass, entry)

    assert float(hass.states.get(CHARGED_TODAY).state) == 1
    assert float(hass.states.get(CHARGED_YEAR).state) == 7


async def test_other_currency_is_not_added(hass, server, entry):
    server.pages = [
        [
            past("2026-07-15T09:00:00Z", 1, 700),
            past("2026-07-15T08:00:00Z", 1, 5050, "DKK"),
        ]
    ]
    await set_up(hass, entry)

    state = hass.states.get(SPENT_TODAY)
    assert state.state == "7.0"
    assert state.attributes["other_currencies"] == {"DKK": 50.5}


async def test_reads_pages_until_last_year(hass, server, entry):
    server.pages = [
        [past("2026-07-15T09:00:00Z", 1), past("2026-05-01T09:00:00Z", 2)],
        # A new session moved this one to the next page, so it shows twice.
        [past("2026-05-01T09:00:00Z", 2), past("2026-02-01T09:00:00Z", 4)],
        [past("2025-11-01T09:00:00Z", 8)],
        [past("2025-10-01T09:00:00Z", 16)],
    ]
    await set_up(hass, entry)

    assert float(hass.states.get(CHARGED_YEAR).state) == 7
    assert server.queries == [
        {"size": "20"},
        {"size": "20", "cursor": "1"},
        {"size": "20", "cursor": "2"},
    ]


async def test_empty_page_is_not_the_end(hass, server, entry):
    # The server can leave sessions out of a page, so a page can be empty.
    server.pages = [
        [past("2026-07-15T09:00:00Z", 1)],
        [],
        [past("2026-02-01T09:00:00Z", 4)],
    ]
    await set_up(hass, entry)

    assert float(hass.states.get(CHARGED_YEAR).state) == 5


async def test_history_without_end_is_unavailable(hass, server, entry, monkeypatch):
    monkeypatch.setattr("custom_components.fastned.api.HISTORY_MAX_PAGES", 3)
    server.pages = [[past("2026-07-15T09:00:00Z")]] * 5
    await set_up(hass, entry)

    assert len(server.queries) == 3
    assert states(hass) == ["unavailable"] * 4


async def test_midnight_resets_today_without_a_request(hass, server, entry, freezer):
    server.pages = [[past("2026-07-15T09:00:00Z", 5)]]
    freezer.move_to(datetime(2026, 7, 15, 21, 30, tzinfo=UTC))
    await set_up(hass, entry)
    assert float(hass.states.get(CHARGED_TODAY).state) == 5

    await go_to(hass, freezer, datetime(2026, 7, 15, 22, 0, 0, tzinfo=UTC))

    assert len(server.queries) == 1
    state = hass.states.get(CHARGED_TODAY)
    assert float(state.state) == 0
    assert state.attributes["last_reset"] == "2026-07-16T00:00:00+02:00"
    assert float(hass.states.get(CHARGED_YEAR).state) == 5


async def test_new_year_resets_all(hass, server, entry, freezer):
    server.pages = [[past("2026-12-31T20:00:00Z", 5)]]
    freezer.move_to(datetime(2026, 12, 31, 22, 30, tzinfo=UTC))
    await set_up(hass, entry)
    assert float(hass.states.get(CHARGED_YEAR).state) == 5

    await go_to(hass, freezer, datetime(2026, 12, 31, 23, 0, 0, tzinfo=UTC))

    assert [float(state) for state in states(hass)] == [0, 0, 0, 0]


async def test_reads_each_hour(hass, server, entry, freezer):
    await set_up(hass, entry)

    await go_to(hass, freezer, NOW + timedelta(minutes=59))
    assert len(server.queries) == 1

    server.pages = [[past("2026-07-15T10:30:00Z", 5)]]
    await go_to(hass, freezer, NOW + timedelta(minutes=61))
    assert len(server.queries) == 2
    assert float(hass.states.get(CHARGED_TODAY).state) == 5


@pytest.mark.parametrize("after", [None, {"status": "STOPPED"}])
async def test_reads_when_a_session_ends(hass, server, entry, freezer, after):
    server.active = {"status": "RUNNING"}
    await set_up(hass, entry)
    await go_to(hass, freezer, NOW + timedelta(seconds=32))
    assert len(server.queries) == 1

    server.active = after
    server.pages = [[past("2026-07-15T10:00:00Z", 5)]]
    await go_to(hass, freezer, NOW + timedelta(seconds=64))

    assert len(server.queries) == 2
    assert float(hass.states.get(CHARGED_TODAY).state) == 5


@pytest.mark.parametrize(
    "failure",
    [
        {"status": 500},
        {"status": 204},
        {"exc": TimeoutError()},
        {"text": "<html>"},
        {"json": []},
        {"json": {}},
        {"json": {"sessions": None}},
        {"json": {"sessions": ["text"]}},
        {"json": {"sessions": [past("yesterday")]}},
        {"json": {"sessions": [{"createdAt": "2026-07-15T09:00:00Z"}]}},
        {"json": {"sessions": [], "hasMore": True}},
        {"json": {"sessions": [], "hasMore": True, "cursor": None}},
        {"json": {"sessions": [], "hasMore": True, "cursor": True}},
    ],
)
async def test_failure_keeps_the_session_sensors(hass, server, entry, freezer, failure):
    server.active = {"status": "RUNNING"}
    server.failure = failure
    await set_up(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    assert states(hass) == ["unavailable"] * 4
    assert hass.states.get("binary_sensor.fastned_account_charging").state == "on"

    # The next try is sooner than after a read that worked.
    server.failure = None
    await go_to(hass, freezer, NOW + timedelta(minutes=5, seconds=2))
    assert [float(state) for state in states(hass)] == [0, 0, 0, 0]


async def test_rejected_login_starts_reauth(hass, server, entry, aioclient_mock):
    aioclient_mock.post(
        f"{BASE}/pub/auth/amplify",
        status=400,
        json={"__type": "NotAuthorizedException"},
    )
    server.failure = {"status": 401}
    await set_up(hass, entry)

    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


@pytest.mark.parametrize(
    ("revenue", "expected"),
    [
        ({"amountWithTaxMinorUnits": 1579, "currency": "EUR"}, (1579, "EUR")),
        ({"amountWithTaxMinorUnits": 0, "currency": "EUR"}, (0, "EUR")),
        ({"amountWithTaxMinorUnits": "1579", "currency": "EUR"}, (None, None)),
        ({"amountWithTaxMinorUnits": 1579, "currency": None}, (None, None)),
        ({"amountWithTaxMinorUnits": 1579}, (None, None)),
        ({}, (None, None)),
        (None, (None, None)),
        ("15.79", (None, None)),
    ],
)
def test_cost(revenue, expected):
    item = past("2026-07-15T09:00:00Z", "10") | {"revenue": revenue}

    page = parse_history({"sessions": [item]})

    assert page.cursor is None
    assert page.sessions == [
        PastSession(
            "2026-07-15T09:00:00Z",
            datetime(2026, 7, 15, 9, tzinfo=UTC),
            None,
            *expected,
        )
    ]
