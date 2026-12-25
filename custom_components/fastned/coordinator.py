"""Coordinators that poll the Fastned server."""

import logging
from abc import abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .api import FastnedAuthError, FastnedClient, FastnedError
from .const import (
    DOMAIN,
    HISTORY_INTERVAL,
    HISTORY_RETRY_INTERVAL,
    NO_SESSION_INTERVAL,
    SESSION_INTERVAL,
)
from .models import ActiveSession, PastSession, Phase

if TYPE_CHECKING:
    from datetime import datetime

    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

# The phases of a session that did not end.
ACTIVE_PHASES = (Phase.PREPARING, Phase.CHARGING)


@dataclass(frozen=True)
class FastnedData:
    """The coordinators of an account."""

    session: SessionCoordinator
    history: HistoryCoordinator


type FastnedConfigEntry = ConfigEntry[FastnedData]


def start_of_day() -> datetime:
    """Return the start of today in the time zone of Home Assistant."""
    return dt_util.start_of_local_day()


def start_of_year() -> datetime:
    """Return the start of this year in the time zone of Home Assistant."""
    return dt_util.start_of_local_day(dt_util.now().date().replace(month=1, day=1))


class FastnedCoordinator[T](DataUpdateCoordinator[T]):
    """Poll one kind of data of an account."""

    def __init__(
        self, hass: HomeAssistant, entry: FastnedConfigEntry, client: FastnedClient
    ) -> None:
        """Set up the coordinator of an account entry."""
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=f"{DOMAIN} {entry.title}"
        )
        self.account_id = str(entry.unique_id)
        self._client = client

    @abstractmethod
    async def _read(self) -> T:
        """Read the data from the server."""

    async def _async_update_data(self) -> T:
        """Read the data. Ask for a new sign-in if the server rejects the login."""
        try:
            return await self._read()
        except FastnedAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except FastnedError as err:
            raise UpdateFailed(str(err)) from err


class SessionCoordinator(FastnedCoordinator[ActiveSession | None]):
    """Poll the active charging session."""

    @property
    def active(self) -> bool:
        """Return if the last read found a session that did not end."""
        return self.data is not None and self.data.phase in ACTIVE_PHASES

    async def _read(self) -> ActiveSession | None:
        """Read the session. Read it more often while it is active."""
        session = await self._client.get_active_session()
        active = session and session.phase in ACTIVE_PHASES
        self.update_interval = SESSION_INTERVAL if active else NO_SESSION_INTERVAL
        return session


class HistoryCoordinator(FastnedCoordinator[list[PastSession]]):
    """Poll the sessions that started this year."""

    async def _read(self) -> list[PastSession]:
        """Read the sessions. Try again sooner after a failure."""
        self.update_interval = HISTORY_RETRY_INTERVAL
        sessions = await self._client.get_history(start_of_year())
        self.update_interval = HISTORY_INTERVAL
        return sessions
