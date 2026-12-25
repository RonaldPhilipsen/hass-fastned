"""Tests for the login probe. Its output must be safe to share."""

import getpass
import io
import json
from typing import TYPE_CHECKING, Any

import aiohttp
import pytest
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from scripts import probe_login

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from homeassistant.core import HomeAssistant
    from yarl import URL

BASE = "https://mobile.api.fastned.nl/bff"
HISTORY_URL = f"{BASE}/v1/sessions/history?size=20"
PHONE = "+31687654321"
PASSWORD = "Test-pässword 1"
CODE = "482915"
USER_ID = "a81bc81b-dead-4e5d-abff-90865d1e13b1"
SESSION_ID = "24ef85ba-206e-427c-99f7-c9be96f719db"
SERVER_TEXT = f"Server text about {PHONE} and {USER_ID}"
SECRETS = (
    PHONE,
    PHONE.removeprefix("+31"),
    PASSWORD,
    CODE,
    USER_ID,
    SESSION_ID,
    SERVER_TEXT,
    "-value",
    "Main street",
)

# Python uses this function when the terminal cannot hide the input. It is not public.
VISIBLE_GETPASS = vars(getpass)["fallback_getpass"]


def token_reply(number: int, **extra: Any) -> dict[str, Any]:
    """Return a reply with tokens."""
    result = {
        "AccessToken": f"access-{number}-value",
        "IdToken": f"id-{number}-value",
        "RefreshToken": f"refresh-{number}-value",
        "ExpiresIn": 3600,
    }
    return {"json": {"AuthenticationResult": result | extra}}


def error(name: str) -> dict[str, Any]:
    """Return an error reply of Cognito."""
    return {"status": 400, "json": {"__type": name, "message": SERVER_TEXT}}


class Server:
    """A mocked server with a reply for each step."""

    def __init__(self) -> None:
        """Set the replies of a login that works."""
        self.headers: list[tuple[str, str]] = []
        self.replies: dict[str, dict[str, Any]] = {
            "USER_SRP_AUTH": {
                "json": {
                    "ChallengeName": "PASSWORD_VERIFIER",
                    "ChallengeParameters": {
                        "SALT": "f3a1",
                        "SECRET_BLOCK": "Zml4ZWQ=",
                        "SRP_B": "abcdef",
                        "USER_ID_FOR_SRP": USER_ID,
                    },
                }
            },
            "PASSWORD_VERIFIER": {
                "json": {
                    "ChallengeName": "SMS_MFA",
                    "ChallengeParameters": {"CODE_DELIVERY_DESTINATION": PHONE},
                    "Session": "session-value",
                }
            },
            "SMS_MFA": token_reply(1, NewDeviceMetadata={"DeviceKey": "device-value"}),
            "REFRESH_TOKEN_AUTH": token_reply(2),
        }

    async def handle(self, method: str, url: URL, data: Any) -> Any:
        """Reply to a login request."""
        body = json.loads(data)
        reply = self.replies[body.get("ChallengeName") or body["AuthFlow"]]
        return AiohttpClientMockResponse(method, url, **reply)


@pytest.fixture
def server(aioclient_mock: AiohttpClientMocker) -> Server:
    """Return a server on which the login works."""
    mocked = Server()
    aioclient_mock.post(f"{BASE}/pub/auth/amplify", side_effect=mocked.handle)
    return mocked


@pytest.fixture
def run(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Callable[..., Awaitable[str]]:
    """Return a function that runs the probe and returns its safe output."""

    async def run_probe(*phones: str) -> str:
        texts = iter(phones or (PHONE,))
        hidden = iter((PASSWORD, CODE))
        monkeypatch.setattr("builtins.input", lambda prompt: next(texts))
        monkeypatch.setattr("getpass.getpass", lambda prompt: next(hidden))
        await probe_login.probe(async_get_clientsession(hass))
        captured = capsys.readouterr()
        output = captured.out + captured.err
        for secret in SECRETS:
            assert secret not in output
        return output

    return run_probe


def account(mock: AiohttpClientMocker, status: int = 200, **kwargs: Any) -> None:
    """Mock the account request."""
    mock.get(f"{BASE}/v1/account", status=status, text=SERVER_TEXT, **kwargs)


def active(mock: AiohttpClientMocker, **kwargs: Any) -> None:
    """Mock the request for the active session. The history is empty."""
    mock.get(f"{BASE}/v1/sessions/active", **kwargs)
    mock.get(HISTORY_URL, json={"sessions": [], "hasMore": False})


async def test_all_steps(run, server, aioclient_mock):
    account(aioclient_mock)
    active(
        aioclient_mock,
        json={
            "id": SESSION_ID,
            "status": "CHARGING",
            "batteryPercentage": 63,
            "currentChargeSpeedInWatts": 150000.5,
            "cumulativeWhDelivered": None,
            "startTime": "2026-12-25T10:00:00Z",
            "contact": {"phone": PHONE, "primary": True},
            "stops": [{"address": "Main street 1"}],
            "byId": {SESSION_ID: 5},
        },
    )

    output = await run()

    lines = [" ".join(line.split()) for line in output.splitlines()]
    # The terminal shows the phone number above this mark.
    assert lines[0] == "--- Share only the lines below this one ---"
    for line in (
        "OK Password",
        "Login step after the password: SMS_MFA",
        "OK Code",
        "Device key: yes",
        "OK Account with access_token: HTTP 200",
        "OK Account with id_token: HTTP 200",
        "OK Refresh",
        "id: string",
        "status: string = CHARGING",
        "batteryPercentage: number = 63",
        "currentChargeSpeedInWatts: number = 150000.5",
        "cumulativeWhDelivered: null",
        "startTime: string",
        "contact: object",
        "phone: string",
        "primary: boolean",
        "stops: array with 1 items",
        "address: string",
        "(hidden name): number",
    ):
        assert line in lines
    assert "2026-12-25T10" not in output
    assert "FAILED" not in output


async def test_tokens_that_the_requests_use(run, server, aioclient_mock):
    async def only_id_token(method: str, url: URL, data: Any) -> Any:
        used = aioclient_mock.mock_calls[-1][3]["Authorization"]
        return AiohttpClientMockResponse(
            method, url, status=200 if "id-" in used else 401
        )

    aioclient_mock.get(f"{BASE}/v1/account", side_effect=only_id_token)
    active(aioclient_mock, status=204)

    output = await run()

    assert "Account with access_token: HTTP 401" in output
    assert "Account with id_token: HTTP 200" in output
    assert [
        call[3]["Authorization"]
        for call in aioclient_mock.mock_calls
        if call[0].lower() == "get"
    ] == [
        "Bearer access-1-value",
        "Bearer id-1-value",
        "Bearer id-2-value",
        "Bearer id-2-value",
    ]


async def test_phone_is_checked(run, server, aioclient_mock):
    account(aioclient_mock)
    active(aioclient_mock, status=404)

    output = await run("06 87654321", "31687654321", " +31 6 8765 4321 ")

    assert output.count("Use the format +31612345678") == 2
    body = json.loads(aioclient_mock.mock_calls[0][2])
    assert body["AuthParameters"]["USERNAME"] == PHONE


async def test_login_without_code(run, server, aioclient_mock):
    server.replies["PASSWORD_VERIFIER"] = token_reply(1)
    account(aioclient_mock)
    active(aioclient_mock, status=204)

    output = await run()

    assert "Login step after the password: none" in output
    assert "Device key: no" in output


@pytest.mark.parametrize(
    ("step", "reply", "message"),
    [
        ("USER_SRP_AUTH", error("NotAuthorizedException"), "InvalidCredentials"),
        ("PASSWORD_VERIFIER", {"text": SERVER_TEXT}, "FastnedConnectionError"),
        (
            "PASSWORD_VERIFIER",
            {"json": {"ChallengeName": "SOFTWARE_TOKEN_MFA"}},
            "SOFTWARE_TOKEN_MFA",
        ),
        ("SMS_MFA", error("CodeMismatchException"), "InvalidCode"),
    ],
)
async def test_failed_login_stops(run, server, aioclient_mock, step, reply, message):
    server.replies[step] = reply

    output = await run()

    assert "FAILED" in output
    assert message in output
    assert all(call[0].lower() == "post" for call in aioclient_mock.mock_calls)


async def test_failed_refresh_continues(run, server, aioclient_mock):
    server.replies["REFRESH_TOKEN_AUTH"] = error("NotAuthorizedException")
    account(aioclient_mock, 401)
    active(aioclient_mock, json={})

    output = await run()

    assert "FAILED  Refresh: FastnedAuthError" in output
    assert "Active session: HTTP 200, 2 bytes" in output
    assert "object without fields" in output


async def test_network_failure_continues(run, server, aioclient_mock):
    # An aiohttp message can hold a part of the reply, so it is not shown.
    failure = aiohttp.ClientError(SERVER_TEXT)
    aioclient_mock.get(f"{BASE}/v1/account", exc=failure)
    active(aioclient_mock, exc=TimeoutError(SERVER_TEXT))

    output = await run()

    assert output.count("ClientError") == 2
    assert "FAILED  Active session: TimeoutError" in output
    assert "OK      Refresh" in output


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ({"status": 204}, "The body is empty"),
        ({"status": 500, "text": SERVER_TEXT}, "The body is not JSON"),
        ({"content": b"\xff\xfe"}, "The body is not JSON"),
        ({"text": "null"}, "null"),
        ({"json": [SESSION_ID]}, "array with 1 items"),
        ({"json": {"status": SESSION_ID}}, "status: string (value hidden)"),
        ({"json": {"status": {"id": SESSION_ID}}}, "status: object"),
        ({"json": {"batteryPercentage": PHONE}}, "string (value hidden)"),
    ],
)
async def test_other_session_replies(run, server, aioclient_mock, reply, expected):
    account(aioclient_mock)
    active(aioclient_mock, **reply)

    assert expected in await run()


def past(day: int, **changes: Any) -> dict[str, Any]:
    """Return a session of the history."""
    return {
        "id": f"{SESSION_ID}-{day}",
        "createdAt": f"2026-12-{day}T10:00:00Z",
        "kwhDelivered": 43.21,
        "revenue": {"amountWithTaxMinorUnits": 3327, "currency": "EUR"},
        "location": {"name": "Main street"},
    } | changes


@pytest.mark.parametrize(("days", "order"), [((25, 24), "yes"), ((24, 25), "no")])
async def test_history(run, server, aioclient_mock, days, order):
    account(aioclient_mock)
    aioclient_mock.get(f"{BASE}/v1/sessions/active", status=204)
    sessions = [past(days[0]), past(days[1], revenue=None)]
    aioclient_mock.get(
        HISTORY_URL, json={"sessions": sessions, "hasMore": True, "cursor": USER_ID}
    )

    output = await run()

    for text in (
        "OK      Read the history",
        "Sessions: 2, more: yes",
        "Without energy: 0, without cost: 1",
        f"Newest first: {order}",
        "currency: string = EUR",
        "kwhDelivered: number\n",
        "amountWithTaxMinorUnits: number\n",
    ):
        assert text in output
    for private in ("43.21", "3327", "2026-12-2"):
        assert private not in output


async def test_unknown_history(run, server, aioclient_mock):
    account(aioclient_mock)
    aioclient_mock.get(f"{BASE}/v1/sessions/active", status=204)
    aioclient_mock.get(HISTORY_URL, json={"items": []})

    assert "FAILED  Read the history: KeyError" in await run()


def test_main_explains_and_stops_at_end_of_input(monkeypatch, capsys):
    def no_input(prompt: str) -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", no_input)
    monkeypatch.setattr(probe_login, "run", probe_login.ask_phone)

    probe_login.main()

    output = capsys.readouterr().out
    assert "stores nothing" in output
    assert output.endswith("Stopped.\n")


def test_main_hides_the_message_of_an_unknown_error(monkeypatch, capsys):
    def broken() -> None:
        raise KeyError(SERVER_TEXT)

    monkeypatch.setattr(probe_login, "run", broken)

    with pytest.raises(SystemExit):
        probe_login.main()

    captured = capsys.readouterr()
    assert "KeyError" in captured.out
    assert SERVER_TEXT not in captured.out + captured.err


def test_main_stops_if_the_terminal_shows_the_password(monkeypatch, capsys):
    typed = io.StringIO(f"{PASSWORD}\n")
    monkeypatch.setattr("sys.stdin", typed)
    monkeypatch.setattr(getpass, "getpass", VISIBLE_GETPASS)
    monkeypatch.setattr(probe_login, "run", lambda: probe_login.ask_hidden("Password"))

    with pytest.raises(SystemExit) as caught:
        probe_login.main()

    assert caught.value.code == 1
    captured = capsys.readouterr()
    assert "cannot hide what you type" in captured.out
    assert "Traceback" not in captured.err
    assert typed.tell() == 0


@pytest.mark.parametrize("ask", ["password", "code"])
async def test_password_and_code_are_never_visible(
    hass, server, aioclient_mock, monkeypatch, ask
):
    def visible(prompt: str) -> str:
        if ask == "code" and "Password" in prompt:
            return PASSWORD
        return VISIBLE_GETPASS(prompt)

    typed = io.StringIO("secret\n")
    monkeypatch.setattr("sys.stdin", typed)
    monkeypatch.setattr("builtins.input", lambda prompt: PHONE)
    monkeypatch.setattr(getpass, "getpass", visible)

    with pytest.raises(getpass.GetPassWarning):
        await probe_login.probe(async_get_clientsession(hass))

    assert typed.tell() == 0
