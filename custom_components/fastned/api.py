"""HTTP client for the Fastned server."""

import json
import logging
from typing import TYPE_CHECKING, Any

import aiohttp

from .const import (
    BASE_URL,
    HISTORY_MAX_PAGES,
    HISTORY_PAGE_SIZE,
    REQUEST_TIMEOUT,
)
from .models import (
    ActiveSession,
    PastSession,
    Phase,
    incomplete_session_fields,
    parse_history,
    parse_session,
    unknown_session_fields,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from .auth import FastnedAuth

_LOGGER = logging.getLogger(__name__)

# The server can use these codes to say that there is no charging session.
NO_SESSION_CODES = (204, 404)


class FastnedError(Exception):
    """Base error of the Fastned client."""


class FastnedConnectionError(FastnedError):
    """The server did not give a usable reply."""


class FastnedAuthError(FastnedError):
    """The server rejected the login."""


class FastnedClient:
    """Read data from the Fastned server."""

    def __init__(self, session: aiohttp.ClientSession, auth: FastnedAuth) -> None:
        """Store the HTTP session and the login."""
        self._session = session
        self._auth = auth
        self._warned_about_status = False
        self._warned_about_values = False

    async def get_active_session(self) -> ActiveSession | None:
        """Return the charging session of the account, or None if there is none."""
        return await self._with_login(self._get_session)

    async def get_history(self, since: datetime) -> list[PastSession]:
        """Return the past sessions that started at or after a time."""
        # A new session can move an older one to the next page, so it shows twice.
        sessions: dict[str, PastSession] = {}
        params = {"size": str(HISTORY_PAGE_SIZE)}
        for _ in range(HISTORY_MAX_PAGES):
            page = await self._with_login(
                lambda token, params=params: self._get(
                    "/v1/sessions/history", parse_history, token, params
                )
            )
            recent = [item for item in page.sessions if item.started >= since]
            sessions.update((item.id, item) for item in recent)
            # The newest sessions come first, so older pages hold nothing recent.
            # An empty page says nothing, because the server can leave sessions out.
            if page.cursor is None or (page.sessions and not recent):
                return list(sessions.values())
            params = params | {"cursor": page.cursor}
        raise FastnedConnectionError("The history of Fastned has no end")

    async def _with_login[T](self, request: Callable[[str], Awaitable[T]]) -> T:
        """Send a request with a token."""
        token = await self._auth.get_token()
        try:
            return await request(token)
        except FastnedAuthError:
            # The server can reject a token before its end. Try a new one, once.
            token = await self._auth.get_token(force_refresh=True)
        return await request(token)

    async def _get_session(self, token: str) -> ActiveSession | None:
        """Read the active session with a token."""
        return await self._get(
            "/v1/sessions/active",
            self._parse_session,
            token,
            empty=NO_SESSION_CODES,
        )

    def _parse_session(self, data: Any) -> ActiveSession | None:  # noqa: ANN401
        """Parse the active session. Log once if its structure is unknown."""
        session = parse_session(data)
        if not self._warned_about_status and (names := unknown_session_fields(data)):
            self._warned_about_status = True
            _LOGGER.warning(
                "Fastned sent a session without a status, so it counts as no session."
                " Field names: %s",
                ", ".join(names),
            )
        if (
            not self._warned_about_values
            and session
            and session.phase is Phase.CHARGING
            and (names := incomplete_session_fields(data))
        ):
            self._warned_about_values = True
            _LOGGER.warning(
                "Fastned sent a charging session without all expected fields."
                " Field names: %s",
                ", ".join(names),
            )
        return session

    async def _get[T](
        self,
        path: str,
        parse: Callable[[Any], T],
        token: str,
        params: dict[str, str] | None = None,
        *,
        empty: tuple[int, ...] = (),
    ) -> T:
        """Send a GET request and parse the JSON reply.

        The data is None if the body is empty or the HTTP code is in empty.
        """
        try:
            async with self._session.get(
                f"{BASE_URL}{path}",
                params=params,
                headers={"Authorization": f"Bearer {token}"},
                # A redirect must not send the token to another address.
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
            ) as response:
                if response.status == 401:
                    raise FastnedAuthError("Fastned rejected the login")
                if response.status in empty:
                    return parse(None)
                if response.status != 200:
                    raise FastnedConnectionError(
                        f"Fastned replied with status {response.status}"
                    )
                text = await response.text()
            data = json.loads(text) if text.strip() else None
            return parse(data)
        except (TimeoutError, aiohttp.ClientError) as err:
            raise FastnedConnectionError("Cannot connect to Fastned") from err
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            raise FastnedConnectionError("Unexpected reply from Fastned") from err
