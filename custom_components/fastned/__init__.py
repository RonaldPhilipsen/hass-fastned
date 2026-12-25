"""The Fastned integration."""

from typing import TYPE_CHECKING

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_change

from .api import FastnedClient
from .auth import FastnedAuth, Tokens
from .coordinator import (
    FastnedConfigEntry,
    FastnedData,
    HistoryCoordinator,
    SessionCoordinator,
)

if TYPE_CHECKING:
    from datetime import datetime

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: FastnedConfigEntry) -> bool:
    """Set up an account."""

    @callback
    def save(tokens: Tokens) -> None:
        """Store new tokens, so that they are still there after a restart."""
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "tokens": tokens.as_dict()}
        )

    http = async_get_clientsession(hass)
    auth = FastnedAuth(http, Tokens.from_dict(entry.data["tokens"]), save)
    client = FastnedClient(http, auth)
    session = SessionCoordinator(hass, entry, client)
    history = HistoryCoordinator(hass, entry, client)
    await session.async_config_entry_first_refresh()
    # Without the history, the sensors of the active session still work.
    await history.async_refresh()
    entry.runtime_data = FastnedData(session, history)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _keep_totals_current(hass, entry)
    return True


def _keep_totals_current(hass: HomeAssistant, entry: FastnedConfigEntry) -> None:
    """Update the totals when a session ends and when a new day starts."""
    session = entry.runtime_data.session
    history = entry.runtime_data.history
    was_active = session.active

    @callback
    def session_changed() -> None:
        """Read the history if the session ended."""
        nonlocal was_active
        ended = was_active and not session.active
        was_active = session.active
        if ended:
            entry.async_create_task(hass, history.async_request_refresh())

    @callback
    def day_changed(now: datetime) -> None:
        """Calculate the totals again. This needs no request."""
        history.async_update_listeners()

    entry.async_on_unload(session.async_add_listener(session_changed))
    entry.async_on_unload(
        async_track_time_change(hass, day_changed, hour=0, minute=0, second=0)
    )


async def async_unload_entry(hass: HomeAssistant, entry: FastnedConfigEntry) -> bool:
    """Unload an account."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
