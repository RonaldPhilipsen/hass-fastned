"""Test the Fastned login with a real account.

Run it from the root of the repository: uv run python scripts/probe_login.py
The output below the mark holds no secrets and no personal data.
"""

import asyncio
import getpass
import json
import re
import signal
import sys
import warnings
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import aiohttp
from homeassistant.helpers.aiohttp_client import SERVER_SOFTWARE

# Python adds the folder of the script to its path, not the root of the repository.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from custom_components.fastned.api import FastnedError
from custom_components.fastned.auth import FastnedAuth, SmsChallenge, Tokens
from custom_components.fastned.const import (
    API_TOKEN,
    BASE_URL,
    HISTORY_PAGE_SIZE,
    REQUEST_TIMEOUT,
)
from custom_components.fastned.models import parse_history

if TYPE_CHECKING:
    from types import FrameType

INTRODUCTION = """\
This script signs in to your Fastned account and reads your account, your active
charging session, and your latest sessions. It does not start, stop, or pay for
anything.
It stores nothing, and it shows no secrets. The phone number that you type stays
visible in the terminal, so share only the lines below the mark.
"""

PHONE_FORMAT = re.compile(r"\+[1-9][0-9]{7,14}")
TOKEN_FIELDS = ("access_token", "id_token")

# The only fields whose values are shown.
SHOWN_VALUES = {
    "status",
    "batteryPercentage",
    "currentChargeSpeedInWatts",
    "cumulativeWhDelivered",
    "currency",
    "hasMore",
}
# A status is a word. Other text can be an id or personal data.
SAFE_TEXT = re.compile(r"[A-Za-z_]{1,40}")
# A field name has few digits. An object can also use ids as its keys.
SAFE_NAME = re.compile(r"(?!(?:.*[0-9]){3})[A-Za-z_][A-Za-z0-9_]{0,49}")

# A session request can use these codes to say that there is no session.
SESSION_CODES = {200, 204, 404}


def show(ok: bool, text: str) -> None:
    """Print the result of a step."""
    print(f"{'OK' if ok else 'FAILED':<8}{text}")


def show_error(step: str, err: Exception) -> None:
    """Print a failure without data from the server.

    The messages of the integration are safe. Other messages can hold a part
    of the reply, so only the name of the exception is shown.
    """
    message = f": {err}" if isinstance(err, FastnedError) else ""
    show(False, f"{step}: {type(err).__name__}{message}")


def ask_phone() -> str:
    """Ask for the phone number until the format is correct."""
    while True:
        phone = "".join(input("Phone number (+31612345678): ").split())
        if PHONE_FORMAT.fullmatch(phone):
            return phone
        print("Use the format +31612345678, with the country code.")


def ask_hidden(prompt: str) -> str:
    """Ask for a secret. Raise GetPassWarning if the terminal would show it."""
    with warnings.catch_warnings():
        # Without this, getpass only warns and then reads visible input.
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(prompt)


def ask_code() -> str:
    """Ask for the code from the text message."""
    return ask_hidden("Code from the text message (hidden): ").strip()


def describe(value: Any, name: str = "", depth: int = 1) -> None:  # noqa: ANN401
    """Print the type of a JSON value, and the fields inside it."""
    text = ""
    match value:
        case dict():
            text = "object" if value else "object without fields"
        case list():
            text = f"array with {len(value)} items"
        case None:
            text = "null"
        case bool():
            text = "boolean"
        case int() | float():
            text = "number"
        case _:
            text = "string"
    if name in SHOWN_VALUES and text in ("boolean", "number", "string"):
        if text != "string" or SAFE_TEXT.fullmatch(value):
            text += f" = {value}"
        else:
            text += " (value hidden)"
    label = f"{name}: " if name else ""
    print(f"{'  ' * depth}{label}{text}")

    if isinstance(value, dict):
        for key, item in value.items():
            safe_key = key if SAFE_NAME.fullmatch(key) else "(hidden name)"
            describe(item, safe_key, depth + 1)
    elif isinstance(value, list) and value:
        print(f"{'  ' * (depth + 1)}First item:")
        describe(value[0], depth=depth + 2)


async def request(
    session: aiohttp.ClientSession, path: str, token: str
) -> tuple[int, bytes]:
    """Send a GET request with a token. Return the HTTP code and the body."""
    async with session.get(
        f"{BASE_URL}{path}",
        headers={"Authorization": f"Bearer {token}"},
        allow_redirects=False,
        timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
    ) as response:
        return response.status, await response.read()


async def sign_in(auth: FastnedAuth) -> Tokens | None:
    """Sign in. Return nothing if the login failed."""
    phone = ask_phone()
    print("--- Share only the lines below this one ---")
    password = ask_hidden("Password (hidden): ")
    step = "Password"
    try:
        result = await auth.sign_in(phone, password)
        show(True, step)
        challenge = "SMS_MFA" if isinstance(result, SmsChallenge) else "none"
        print(f"        Login step after the password: {challenge}")
        if isinstance(result, SmsChallenge):
            step = "Code"
            result = await auth.confirm_sms(result, ask_code())
            show(True, step)
    except FastnedError as err:
        show_error(step, err)
        return None
    print(f"        Device key: {'yes' if result.device_key else 'no'}")
    return result


async def check_account(session: aiohttp.ClientSession, tokens: Tokens) -> str:
    """Try both tokens. Return the name of the token that the server accepts."""
    accepted = []
    for field in TOKEN_FIELDS:
        step = f"Account with {field}"
        try:
            status, _ = await request(session, "/v1/account", getattr(tokens, field))
        except (TimeoutError, aiohttp.ClientError) as err:
            show_error(step, err)
            continue
        show(status == 200, f"{step}: HTTP {status}")
        if status == 200:
            accepted.append(field)
    return accepted[0] if accepted else API_TOKEN


async def show_reply(
    session: aiohttp.ClientSession, step: str, path: str, token: str, codes: set[int]
) -> Any:  # noqa: ANN401
    """Print the structure of a reply. Return its data, or None if it has none."""
    try:
        status, body = await request(session, path, token)
    except (TimeoutError, aiohttp.ClientError) as err:
        show_error(step, err)
        return None
    show(status in codes, f"{step}: HTTP {status}, {len(body)} bytes")
    if not body:
        print("  The body is empty.")
        return None
    try:
        data = json.loads(body)
    except ValueError:
        print("  The body is not JSON.")
        return None
    describe(data)
    return data if status == 200 else None


async def check_history(session: aiohttp.ClientSession, token: str) -> None:
    """Print the structure of the latest sessions, and if the integration reads it."""
    path = f"/v1/sessions/history?size={HISTORY_PAGE_SIZE}"
    data = await show_reply(session, "History", path, token, {200})
    if data is None:
        return
    try:
        page = parse_history(data)
    except (AttributeError, KeyError, TypeError, ValueError) as err:
        show(False, f"Read the history: {type(err).__name__}")
        return
    show(True, "Read the history")
    times = [item.started for item in page.sessions]
    without_energy = sum(item.energy_kwh is None for item in page.sessions)
    without_cost = sum(item.cost_minor is None for item in page.sessions)
    print(f"        Sessions: {len(times)}, more: {'yes' if page.cursor else 'no'}")
    print(f"        Without energy: {without_energy}, without cost: {without_cost}")
    newest_first = times == sorted(times, reverse=True)
    print(f"        Newest first: {'yes' if newest_first else 'no'}")


async def probe(session: aiohttp.ClientSession) -> None:
    """Do all steps."""
    updates: list[Tokens] = []
    auth = FastnedAuth(session, on_update=updates.append)
    tokens = await sign_in(auth)
    if tokens is None:
        return
    field = await check_account(session, tokens)
    try:
        await auth.get_token(force_refresh=True)
        show(True, "Refresh")
    except FastnedError as err:
        show_error("Refresh", err)
    # The last update holds the new tokens, or the first ones if the refresh failed.
    token = getattr(updates[-1], field)
    print(f"        Token for the next steps: {field}")
    await show_reply(
        session, "Active session", "/v1/sessions/active", token, SESSION_CODES
    )
    await check_history(session, token)


async def probe_with_new_session() -> None:
    """Do all steps with an HTTP session of their own."""
    # The questions block the event loop, so a connection can go stale meanwhile.
    async with aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(force_close=True),
        headers={"User-Agent": SERVER_SOFTWARE},
    ) as session:
        await probe(session)


def stop(signum: int, frame: FrameType | None) -> NoReturn:
    """Stop at once. The handler of asyncio waits until a question has an answer."""
    raise KeyboardInterrupt


def run() -> None:
    """Run the probe."""
    signal.signal(signal.SIGINT, stop)
    asyncio.run(probe_with_new_session())


def main() -> None:
    """Explain the script and run it. Never show a traceback."""
    print(INTRODUCTION)
    try:
        run()
    except EOFError, KeyboardInterrupt:
        print("\nStopped.")
    except getpass.GetPassWarning:
        print(
            "This terminal cannot hide what you type, so the script stopped."
            " Run it in a normal terminal window."
        )
        sys.exit(1)
    except Exception as err:
        show_error("Unexpected error", err)
        sys.exit(1)


if __name__ == "__main__":
    main()
