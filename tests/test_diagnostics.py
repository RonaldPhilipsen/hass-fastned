"""Tests for the diagnostics of the Fastned integration."""

import json
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)

from custom_components.fastned.const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from pytest_homeassistant_custom_component.test_util.aiohttp import (
        AiohttpClientMocker,
    )
    from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

BASE = "https://mobile.api.fastned.nl/bff"
SESSION_URL = f"{BASE}/v1/sessions/active"
HISTORY_URL = f"{BASE}/v1/sessions/history"
HISTORY = {
    "sessions": [
        {
            "id": "past-value",
            "createdAt": datetime.now(UTC).isoformat(),
            "kwhDelivered": 98.7,
            "revenue": None,
            "location": {"name": "Private place"},
        }
    ],
    "hasMore": False,
}
USER_ID = "a81bc81b-dead-4e5d-abff-90865d1e13b1"
SESSION_ID = "24ef85ba-206e-427c-99f7-c9be96f719db"
PHONE = "+31612345678"


async def diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    entry: MockConfigEntry,
) -> Any:
    """Set up an entry and download its diagnostics."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return await get_diagnostics_for_config_entry(hass, hass_client, entry)


def account_entry(expires_at: float) -> MockConfigEntry:
    """Return an account entry with data that must stay private."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=PHONE,
        unique_id=f"account_{USER_ID}",
        data={
            "phone": PHONE,
            "tokens": {
                "access_token": "access-value",
                "id_token": "id-value",
                "refresh_token": "refresh-value",
                "expires_at": expires_at,
                "device_key": "device-value",
            },
        },
    )


@pytest.mark.parametrize(
    ("reply", "values", "interval"),
    [
        (
            {
                "json": {
                    "session": {
                        "id": SESSION_ID,
                        "customer": USER_ID,
                        "status": "RUNNING",
                        "batteryPercentage": 55,
                        "currentChargeSpeedInWatts": 143000,
                        "cumulativeWhDelivered": 21500,
                        "startTime": "2026-12-25T10:00:00Z",
                    }
                }
            },
            {
                "phase": "charging",
                "battery": 55,
                "power_w": 143000,
                "energy_wh": 21500,
                "started": "2026-12-25T10:00:00+00:00",
            },
            30,
        ),
        (
            {"status": 204},
            dict.fromkeys(("phase", "battery", "power_w", "energy_wh", "started")),
            300,
        ),
    ],
)
async def test_account_diagnostics_has_no_secrets(
    hass, hass_client, aioclient_mock: AiohttpClientMocker, reply, values, interval
):
    aioclient_mock.get(SESSION_URL, **reply)
    aioclient_mock.get(HISTORY_URL, json=HISTORY)
    expires_at = int(time.time()) + 86400

    result = await diagnostics(hass, hass_client, account_entry(expires_at))

    # The comparison is exact, so only the fields that are listed can be in it.
    assert result == values | {
        "update_interval_seconds": interval,
        "last_update_success": True,
        "history_sessions": 1,
        "history_sessions_without_cost": 1,
        "history_last_update_success": True,
        "token_expires_at": datetime.fromtimestamp(expires_at, UTC).isoformat(),
    }
    text = json.dumps(result)
    for secret in ("-value", USER_ID, SESSION_ID, PHONE, "Private", "98.7"):
        assert secret not in text


async def test_diagnostics_of_an_entry_that_is_not_loaded(
    hass, hass_client, aioclient_mock: AiohttpClientMocker
):
    aioclient_mock.get(SESSION_URL, status=204)
    aioclient_mock.get(HISTORY_URL, json=HISTORY)
    entry = account_entry(time.time() + 86400)
    await diagnostics(hass, hass_client, entry)
    assert await hass.config_entries.async_unload(entry.entry_id)

    result = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert result == {"loaded": False}
