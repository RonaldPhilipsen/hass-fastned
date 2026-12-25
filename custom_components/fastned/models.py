"""Data from the Fastned server.

The parse functions raise KeyError, TypeError, ValueError, or AttributeError
when a reply does not have the expected structure.
"""

import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

# The field of the reply that holds the active session, and the fields inside it.
SESSION = "session"
SESSION_STATUS = "status"
SESSION_BATTERY = "batteryPercentage"
SESSION_POWER = "currentChargeSpeedInWatts"
SESSION_ENERGY = "cumulativeWhDelivered"
SESSION_STARTED = "startTime"

# The fields of a session that hold its values. The names are not confirmed.
SESSION_VALUES = (SESSION_BATTERY, SESSION_POWER, SESSION_ENERGY, SESSION_STARTED)

# A larger number is a time in milliseconds. In seconds it is after the year 5000.
MAX_EPOCH_SECONDS = 100_000_000_000

# A name that is safe to log. An object can use ids or numbers as its names.
SAFE_NAME = re.compile(r"(?!(?:.*[0-9]){3})[A-Za-z_][A-Za-z0-9_]{0,49}")


class Phase(StrEnum):
    """The phase of a charging session."""

    PREPARING = "preparing"
    CHARGING = "charging"
    FINISHED = "finished"
    ERROR = "error"


# The Fastned app shows each other status as charging.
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


@dataclass(frozen=True)
class ActiveSession:
    """The charging session of an account."""

    phase: Phase
    battery: float | None
    power_w: float | None
    energy_wh: float | None
    started: datetime | None


@dataclass(frozen=True)
class PastSession:
    """A session in the history of an account.

    The cost is in the smallest unit of the currency, for example cents. It is
    None until Fastned adds it. The currency is None if there is no cost.
    """

    id: str
    started: datetime
    energy_kwh: float | None
    cost_minor: int | None
    currency: str | None


@dataclass(frozen=True)
class HistoryPage:
    """A part of the history. The cursor is None if it is the last part."""

    sessions: list[PastSession]
    cursor: str | None


def _as_optional_object(value: Any) -> dict[str, Any] | None:
    """Return the value if it is an object or None."""
    if value is not None and not isinstance(value, dict):
        raise TypeError("Expected an object")
    return value


def _number(value: Any) -> float | None:
    """Return the value if it is a usable number."""
    # In Python, a boolean is also a number.
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None


def _moment(value: Any) -> datetime | None:
    """Return the time of an ISO 8601 text or of a number since 1970."""
    try:
        if isinstance(value, str):
            moment = datetime.fromisoformat(value)
            if moment.tzinfo is None:
                return moment.replace(tzinfo=UTC)
            return moment.astimezone(UTC)
        if (number := _number(value)) is None:
            return None
        if abs(number) > MAX_EPOCH_SECONDS:
            number /= 1000
        return datetime.fromtimestamp(number, UTC)
    except OSError, OverflowError, ValueError:
        return None


def parse_session(data: Any) -> ActiveSession | None:
    """Parse the active session. Return None if there is no session."""
    if (reply := _as_optional_object(data)) is None:
        return None
    if (session := _as_optional_object(reply.get(SESSION))) is None:
        return None
    status = session.get(SESSION_STATUS)
    if not isinstance(status, str):
        return None
    return ActiveSession(
        phase=PHASES.get(status, Phase.CHARGING),
        battery=_number(session.get(SESSION_BATTERY)),
        power_w=_number(session.get(SESSION_POWER)),
        energy_wh=_number(session.get(SESSION_ENERGY)),
        started=_moment(session.get(SESSION_STARTED)),
    )


def unknown_session_fields(data: Any) -> list[str]:
    """Return the field names of a session that has no status text.

    The data must be a reply that parse_session accepts. The list is empty if
    there is no session or if the status is text. It hides names that can hold
    an id, and it has no values.
    """
    session = (data or {}).get(SESSION)
    if not session or isinstance(session.get(SESSION_STATUS), str):
        return []
    return _safe_names(session)


def incomplete_session_fields(data: Any) -> list[str]:
    """Return the field names of a session that lacks a field with a value.

    The rules of unknown_session_fields apply. The list is empty if there is no
    session or if it has all fields, also when their values are null.
    """
    session = (data or {}).get(SESSION)
    if not session or all(name in session for name in SESSION_VALUES):
        return []
    return _safe_names(session)


def _safe_names(session: dict[str, Any]) -> list[str]:
    """Return the sorted field names, without names that can hold an id."""
    return sorted(
        name if SAFE_NAME.fullmatch(name) else "(hidden name)" for name in session
    )


def parse_history(data: Any) -> HistoryPage:
    """Parse one part of the history.

    A session that cannot be read is an error. Without it, a total would be too
    low and nobody would know.
    """
    if not isinstance(sessions := data["sessions"], list):
        raise TypeError("Expected a list")
    cursor = None
    if data.get("hasMore"):
        cursor = data["cursor"]
        if isinstance(cursor, bool) or not isinstance(cursor, str | int):
            raise TypeError("Expected a cursor")
    return HistoryPage(
        [_past_session(item) for item in sessions],
        None if cursor is None else str(cursor),
    )


def _past_session(item: Any) -> PastSession:
    """Parse one session of the history."""
    if (started := _moment(item["createdAt"])) is None:
        raise ValueError("Expected a time")
    cost, currency = _cost(item.get("revenue"))
    return PastSession(
        id=str(item["id"]),
        started=started,
        energy_kwh=_number(item.get("kwhDelivered")),
        cost_minor=cost,
        currency=currency,
    )


def _cost(revenue: Any) -> tuple[int | None, str | None]:
    """Return the cost with tax and its currency, or None twice if it is unknown."""
    if not isinstance(revenue, dict):
        return None, None
    amount = _number(revenue.get("amountWithTaxMinorUnits"))
    currency = revenue.get("currency")
    # An amount without a currency has no meaning.
    if amount is None or not isinstance(currency, str):
        return None, None
    return round(amount), currency
