"""Tests for the Fastned account device and its charging session."""

import json
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import aiohttp
import pytest
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.fastned.const import DOMAIN
from custom_components.fastned.models import ActiveSession, Phase, parse_session

if TYPE_CHECKING:
    from freezegun.api import FrozenDateTimeFactory
    from homeassistant.core import HomeAssistant
    from yarl import URL

BASE = "https://mobile.api.fastned.nl/bff"
AUTH_URL = f"{BASE}/pub/auth/amplify"
SESSION_URL = f"{BASE}/v1/sessions/active"
HISTORY_URL = f"{BASE}/v1/sessions/history"
USER_ID = "a81bc81b-dead-4e5d-abff-90865d1e13b1"
SESSION_ID = "24ef85ba-206e-427c-99f7-c9be96f719db"
ACCOUNT_ID = f"account_{USER_ID}"

CHARGING = "binary_sensor.fastned_account_charging"
BATTERY = "sensor.fastned_account_battery"
SPEED = "sensor.fastned_account_charging_speed"
ENERGY = "sensor.fastned_account_energy_delivered"
START = "sensor.fastned_account_session_start"
SENSORS = (BATTERY, SPEED, ENERGY, START)

RUNNING = {
    "id": SESSION_ID,
    "status": "RUNNING",
    "batteryPercentage": 55,
    "currentChargeSpeedInWatts": 143000,
    "cumulativeWhDelivered": 21500,
    "startTime": "2026-12-25T10:00:00Z",
}
STARTED = datetime(2026, 12, 25, 10, tzinfo=UTC)


def session_reply(**changes: Any) -> dict[str, Any]:
    """Return a reply with a session. The server puts it in an object."""
    return {"json": {"session": RUNNING | changes}}


PHASES = {
    "PENDING_AUTHORISATION": Phase.PREPARING,
    "PENDING_START": Phase.PREPARING,
    "PENDING_CANCELLATION": Phase.PREPARING,
    "AWAITING_FIRST_ENERGY": Phase.PREPARING,
    "RUNNING": Phase.CHARGING,
    "STOP_REQUESTED": Phase.CHARGING,
    "PENDING_STOP": Phase.CHARGING,
    "STOPPED": Phase.FINISHED,
    "CANCELLED": Phase.FINISHED,
    "AUTHORISATION_REJECTED": Phase.ERROR,
    "ERROR": Phase.ERROR,
}


class Server:
    """A mocked server that accepts one id token."""

    def __init__(self, mock: AiohttpClientMocker) -> None:
        """Start with a session that charges."""
        self.mock = mock
        self.valid_token: str | None = "id-value-1"
        self.session: dict[str, Any] = session_reply()
        self.refresh: dict[str, Any] = {
            "json": {
                "AuthenticationResult": {
                    "AccessToken": "access-value-2",
                    "IdToken": "id-value-2",
                    "ExpiresIn": 3600,
                }
            }
        }
        mock.get(SESSION_URL, side_effect=self._reply_session)
        mock.get(HISTORY_URL, json={"sessions": [], "hasMore": False})
        mock.post(AUTH_URL, side_effect=self._reply_refresh)

    async def _reply_session(self, method: str, url: URL, data: Any) -> Any:
        """Reply to a request for the session."""
        headers = self.mock.mock_calls[-1][3]
        if headers != {"Authorization": f"Bearer {self.valid_token}"}:
            return AiohttpClientMockResponse(method, url, status=401)
        return AiohttpClientMockResponse(method, url, **self.session)

    async def _reply_refresh(self, method: str, url: URL, data: Any) -> Any:
        """Reply to a refresh of the tokens."""
        assert json.loads(data)["AuthFlow"] == "REFRESH_TOKEN_AUTH"
        return AiohttpClientMockResponse(method, url, **self.refresh)

    def count(self, url: str) -> int:
        """Return the number of requests to an address."""
        return sum(str(call[1]) == url for call in self.mock.mock_calls)


@pytest.fixture
def server(aioclient_mock: AiohttpClientMocker) -> Server:
    """Return the mocked server."""
    return Server(aioclient_mock)


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    """Add an account entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Fastned account",
        unique_id=ACCOUNT_ID,
        data={
            "tokens": {
                "access_token": "access-value-1",
                "id_token": "id-value-1",
                "refresh_token": "refresh-value-1",
                "expires_at": time.time() + 86400,
                "device_key": "device-value",
            },
        },
    )
    entry.add_to_hass(hass)
    return entry


async def set_up(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the account entry."""
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def poll(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: int = 301
) -> None:
    """Let some time pass."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def reauth_flows(hass: HomeAssistant) -> list[Any]:
    """Return the flows that ask the user to sign in again."""
    return [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == SOURCE_REAUTH
    ]


async def test_charging(hass, server, entry):
    await set_up(hass, entry)

    assert hass.states.get(CHARGING).state == "on"
    assert hass.states.get(BATTERY).state == "55"
    assert hass.states.get(SPEED).state == "143.0"
    assert hass.states.get(ENERGY).state == "21.5"
    assert hass.states.get(START).state == "2026-12-25T10:00:00+00:00"


async def test_attributes(hass, server, entry):
    await set_up(hass, entry)

    expected = {
        CHARGING: ("Charging", "battery_charging", None, None),
        BATTERY: ("Battery", "battery", "%", "measurement"),
        SPEED: ("Charging speed", "power", "kW", "measurement"),
        ENERGY: ("Energy delivered", "energy", "kWh", "total_increasing"),
        START: ("Session start", "timestamp", None, None),
    }
    for entity_id, (name, device_class, unit, state_class) in expected.items():
        attributes = {
            "friendly_name": f"Fastned account {name}",
            "device_class": device_class,
            "unit_of_measurement": unit,
            "state_class": state_class,
        }
        # The comparison is exact, so no identifier can hide in an attribute.
        assert hass.states.get(entity_id).attributes == {
            key: value for key, value in attributes.items() if value
        }


async def test_device_and_unique_ids(hass, server, entry):
    await set_up(hass, entry)

    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, ACCOUNT_ID), entry.entry_id
    )
    assert device is not None
    assert device.name == "Fastned account"
    assert device.manufacturer == "Fastned"
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert {entity.unique_id for entity in entities} == {
        f"{ACCOUNT_ID}_charging",
        f"{ACCOUNT_ID}_battery",
        f"{ACCOUNT_ID}_charging_speed",
        f"{ACCOUNT_ID}_energy_delivered",
        f"{ACCOUNT_ID}_session_start",
        f"{ACCOUNT_ID}_charged_today",
        f"{ACCOUNT_ID}_charged_this_year",
        f"{ACCOUNT_ID}_spent_today",
        f"{ACCOUNT_ID}_spent_this_year",
    }


@pytest.mark.parametrize(
    "reply",
    [
        {"status": 204},
        {"status": 404, "text": "{}"},
        {"status": 404, "text": "<html>"},
        {"text": ""},
        {"text": " \n"},
        {"text": "null"},
        {"text": "{}"},
        {"json": {"session": None}},
        {"json": {"session": {}}},
        {"json": {"session": {"batteryPercentage": 55}}},
        {"json": {"session": {"status": None}}},
    ],
)
async def test_no_session(hass, server, entry, reply):
    server.session = reply
    await set_up(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(CHARGING).state == "off"
    for entity_id in SENSORS:
        assert hass.states.get(entity_id).state == "unknown"


@pytest.mark.parametrize(
    "reply",
    [
        {"json": [RUNNING]},
        {"json": {"session": [RUNNING]}},
        {"json": {"session": []}},
        {"json": {"session": "RUNNING"}},
        {"json": {"session": 5}},
        {"json": {"session": False}},
        {"text": "[]"},
        {"text": '"RUNNING"'},
        {"text": "5"},
        {"text": "false"},
        {"text": "<html>"},
        {"response": b"\xff\xfe"},
        {"status": 302},
        {"status": 403},
        {"status": 500},
    ],
)
async def test_unexpected_reply_is_unavailable_then_recovers(
    hass, server, entry, freezer, reply
):
    await set_up(hass, entry)
    server.session = reply
    await poll(hass, freezer)

    for entity_id in (CHARGING, *SENSORS):
        assert hass.states.get(entity_id).state == "unavailable"
    assert reauth_flows(hass) == []

    server.session = session_reply()
    await poll(hass, freezer)

    assert hass.states.get(CHARGING).state == "on"


@pytest.mark.parametrize(("status", "phase"), PHASES.items())
async def test_every_status_maps_to_phase(hass, server, entry, status, phase):
    server.session = session_reply(status=status)
    await set_up(hass, entry)

    assert entry.runtime_data.session.data.phase is phase
    assert hass.states.get(CHARGING).state == (
        "on" if phase is Phase.CHARGING else "off"
    )
    assert hass.states.get(BATTERY).state == "55"


async def test_unknown_status_is_charging(hass, server, entry):
    server.session = session_reply(status="SOMETHING_NEW")
    await set_up(hass, entry)

    assert hass.states.get(CHARGING).state == "on"


@pytest.mark.parametrize("value", ["55", True, [], {}, float("nan"), 10**400])
def test_field_with_wrong_type_is_none(value):
    session = parse_session(
        {
            "session": {
                "status": "RUNNING",
                "batteryPercentage": value,
                "currentChargeSpeedInWatts": value,
                "cumulativeWhDelivered": value,
                "startTime": value,
            }
        }
    )

    assert session == ActiveSession(Phase.CHARGING, None, None, None, None)


def test_missing_fields_are_none():
    assert parse_session({"session": {"status": "PENDING_START"}}) == ActiveSession(
        Phase.PREPARING, None, None, None, None
    )


@pytest.mark.parametrize(
    ("value", "started"),
    [
        ("2026-12-25T10:00:00Z", STARTED),
        ("2026-12-25T11:00:00+01:00", STARTED),
        ("2026-12-25T10:00:00", STARTED),
        ("2026-12-25T10:00:00.000", STARTED),
        (int(STARTED.timestamp()), STARTED),
        (int(STARTED.timestamp()) * 1000, STARTED),
        (STARTED.timestamp() * 1000, STARTED),
        ("yesterday", None),
        ("", None),
        ("0001-01-01T00:00:00+05:00", None),
        (1e300, None),
        (None, None),
    ],
)
def test_start_time_formats(value, started):
    session = parse_session({"session": {"status": "RUNNING", "startTime": value}})

    assert session is not None
    assert session.started == started
    assert session.started is None or session.started.tzinfo is UTC


@pytest.mark.parametrize(
    ("reply", "seconds"),
    [
        *(
            (
                {"json": {"session": {"status": status}}},
                30 if phase in (Phase.PREPARING, Phase.CHARGING) else 300,
            )
            for status, phase in PHASES.items()
        ),
        ({"status": 204}, 300),
    ],
)
async def test_interval(hass, server, entry, freezer, reply, seconds):
    server.session = reply
    await set_up(hass, entry)
    assert server.count(SESSION_URL) == 1

    await poll(hass, freezer, seconds - 2)
    assert server.count(SESSION_URL) == 1

    await poll(hass, freezer, 4)
    assert server.count(SESSION_URL) == 2


async def test_interval_follows_the_session(hass, server, entry, freezer):
    server.session = {"status": 204}
    await set_up(hass, entry)
    server.session = session_reply()
    await poll(hass, freezer, 302)
    assert hass.states.get(CHARGING).state == "on"

    server.session = session_reply(status="STOPPED")
    await poll(hass, freezer, 32)

    assert hass.states.get(CHARGING).state == "off"


async def test_401_refreshes_once_then_retries(hass, server, entry, freezer):
    await set_up(hass, entry)
    server.valid_token = "id-value-2"
    server.session = session_reply(batteryPercentage=56)
    await poll(hass, freezer, 31)

    assert hass.states.get(BATTERY).state == "56"
    assert server.count(AUTH_URL) == 1
    assert server.count(SESSION_URL) == 3
    assert reauth_flows(hass) == []


async def test_second_401_starts_reauth(hass, server, entry):
    server.valid_token = None
    await set_up(hass, entry)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(reauth_flows(hass)) == 1
    assert server.count(AUTH_URL) == 1
    assert server.count(SESSION_URL) == 2


async def test_rejected_refresh_starts_reauth(hass, server, entry, freezer):
    await set_up(hass, entry)
    server.valid_token = None
    server.refresh = {"status": 400, "json": {"__type": "NotAuthorizedException"}}
    await poll(hass, freezer, 31)

    assert len(reauth_flows(hass)) == 1
    assert hass.states.get(CHARGING).state == "unavailable"


@pytest.mark.parametrize("failure", [TimeoutError(), aiohttp.ClientError()])
@pytest.mark.parametrize("part", ["session", "refresh"])
async def test_network_failure_does_not_start_reauth(
    hass, server, entry, freezer, part, failure
):
    await set_up(hass, entry)
    if part == "refresh":
        server.valid_token = "id-value-2"
        server.refresh = {"exc": failure}
    else:
        server.session = {"exc": failure}
    await poll(hass, freezer, 31)

    assert hass.states.get(CHARGING).state == "unavailable"
    assert reauth_flows(hass) == []


async def test_network_failure_at_start_retries_later(hass, server, entry):
    server.session = {"exc": TimeoutError()}
    await set_up(hass, entry)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert reauth_flows(hass) == []


async def test_new_tokens_are_saved_without_reload(hass, server, entry, freezer):
    await set_up(hass, entry)
    data = entry.runtime_data
    server.valid_token = "id-value-2"
    await poll(hass, freezer, 31)

    assert entry.data == {
        "tokens": {
            "access_token": "access-value-2",
            "id_token": "id-value-2",
            "refresh_token": "refresh-value-1",
            "expires_at": time.time() + 3600,
            "device_key": "device-value",
        },
    }
    assert entry.runtime_data is data
    assert entry.state is ConfigEntryState.LOADED


async def test_unload(hass, server, entry):
    await set_up(hass, entry)

    assert await hass.config_entries.async_unload(entry.entry_id)

    assert entry.state is ConfigEntryState.NOT_LOADED
    assert hass.states.get(CHARGING).state == "unavailable"


# The start of each token value. "-value" alone also matches code in a traceback.
TOKEN_VALUES = ("access-value", "id-value", "refresh-value", "device-value")


def own_logs(caplog: pytest.LogCaptureFixture) -> str:
    """Return the logs about this integration, with their tracebacks."""
    return "\n".join(
        logging.Formatter().format(record)
        for record in caplog.records
        # Home Assistant logs the failures of a setup itself.
        if DOMAIN in record.name or record.name == "homeassistant.config_entries"
    )


async def test_no_secret_in_logs(hass, server, entry, freezer, caplog):
    caplog.set_level(logging.DEBUG)
    await set_up(hass, entry)
    server.session = {"text": f"broken {SESSION_ID}"}
    await poll(hass, freezer, 31)
    server.valid_token = None
    await poll(hass, freezer, 31)

    logs = own_logs(caplog)
    assert "Unexpected reply from Fastned" in logs
    for secret in (*TOKEN_VALUES, USER_ID, SESSION_ID):
        assert secret not in logs


async def test_no_secret_in_logs_of_a_rejected_setup(hass, server, entry, caplog):
    caplog.set_level(logging.DEBUG)
    server.valid_token = None
    server.refresh = {
        "status": 400,
        "json": {"__type": "NotAuthorizedException", "message": "about refresh-value"},
    }
    await set_up(hass, entry)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    logs = own_logs(caplog)
    assert "Fastned rejected the login" in logs
    for secret in (*TOKEN_VALUES, USER_ID, SESSION_ID):
        assert secret not in logs


def warnings_of(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return the warnings and errors of the integration."""
    return [
        record.getMessage()
        for record in caplog.records
        if DOMAIN in record.name and record.levelno >= logging.WARNING
    ]


async def test_session_without_status_warns_once(hass, server, entry, freezer, caplog):
    server.session = {
        "json": {
            "session": {
                "state": "private text",
                "batteryPercentage": 55,
                "status": 3,
                "abc123": "x",
                SESSION_ID: "x",
                "+31612345678": "x",
            }
        }
    }
    await set_up(hass, entry)
    await poll(hass, freezer)

    assert server.count(SESSION_URL) == 2
    assert hass.states.get(CHARGING).state == "off"
    assert warnings_of(caplog) == [
        "Fastned sent a session without a status, so it counts as no session."
        " Field names: (hidden name), (hidden name), (hidden name),"
        " batteryPercentage, state, status"
    ]


@pytest.mark.parametrize(
    "reply",
    [
        {"status": 204},
        {"text": "{}"},
        {"json": {"session": None}},
        {"json": {"session": {}}},
        session_reply(),
    ],
)
async def test_usual_session_reply_does_not_warn(hass, server, entry, caplog, reply):
    server.session = reply
    await set_up(hass, entry)

    assert warnings_of(caplog) == []


async def test_requests_do_not_follow_redirects(
    hass, server, entry, aioclient_mock, monkeypatch
):
    follows: list[bool] = []
    match_request = aioclient_mock.match_request

    async def spy(*args: Any, allow_redirects: bool = True, **kwargs: Any) -> Any:
        follows.append(allow_redirects)
        return await match_request(*args, **kwargs)

    monkeypatch.setattr(aioclient_mock, "match_request", spy)
    await set_up(hass, entry)

    assert follows == [False, False]


VALUE_FIELDS = (
    "batteryPercentage",
    "currentChargeSpeedInWatts",
    "cumulativeWhDelivered",
    "startTime",
)
INCOMPLETE = (
    "Fastned sent a charging session without all expected fields. Field names: "
)


@pytest.mark.parametrize("missing", VALUE_FIELDS)
async def test_charging_session_without_a_field_warns_once(
    hass, server, entry, freezer, caplog, missing
):
    session = {key: value for key, value in RUNNING.items() if key != missing}
    server.session = {"json": {"session": session | {SESSION_ID: "private text"}}}
    await set_up(hass, entry)
    await poll(hass, freezer, 31)

    assert server.count(SESSION_URL) == 2
    assert hass.states.get(CHARGING).state == "on"
    names = ", ".join(sorted(["(hidden name)", *session]))
    assert warnings_of(caplog) == [INCOMPLETE + names]


@pytest.mark.parametrize(
    "session",
    [
        {"status": "RUNNING"} | dict.fromkeys(VALUE_FIELDS),
        {"status": "PENDING_START"},
        {"status": "STOPPED"},
        {"status": "ERROR"},
    ],
)
async def test_session_that_does_not_warn(hass, server, entry, caplog, session):
    server.session = {"json": {"session": session}}
    await set_up(hass, entry)

    assert warnings_of(caplog) == []


async def test_both_session_warnings_can_show(hass, server, entry, freezer, caplog):
    server.session = {"json": {"session": {"state": "x"}}}
    await set_up(hass, entry)
    server.session = {"json": {"session": {"status": "RUNNING"}}}
    await poll(hass, freezer)

    assert len(warnings_of(caplog)) == 2
