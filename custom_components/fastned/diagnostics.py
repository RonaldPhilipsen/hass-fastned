"""Diagnostics of the Fastned integration.

The result holds only the fields that are named here. A new field of a config
entry or of the server data therefore never shows by accident.
"""

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntryState

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .coordinator import FastnedConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: FastnedConfigEntry
) -> dict[str, Any]:
    """Return the state of the data and of the login, without secrets."""
    # Only a loaded entry has a coordinator.
    if entry.state is not ConfigEntryState.LOADED:
        return {"loaded": False}
    coordinator = entry.runtime_data.session
    history = entry.runtime_data.history
    sessions = history.data or []
    session = coordinator.data
    interval = coordinator.update_interval
    expires_at = entry.data["tokens"]["expires_at"]
    return {
        "phase": session and session.phase,
        "battery": session and session.battery,
        "power_w": session and session.power_w,
        "energy_wh": session and session.energy_wh,
        "started": session and session.started,
        "update_interval_seconds": interval and interval.total_seconds(),
        "last_update_success": coordinator.last_update_success,
        "history_sessions": len(sessions),
        "history_sessions_without_cost": sum(
            item.cost_minor is None for item in sessions
        ),
        "history_last_update_success": history.last_update_success,
        "token_expires_at": datetime.fromtimestamp(expires_at, UTC),
    }
