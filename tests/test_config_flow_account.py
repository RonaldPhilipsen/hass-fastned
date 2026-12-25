"""Tests for the sign-in to a Fastned account from the user interface."""

import base64
import json
import logging
from typing import TYPE_CHECKING, Any

import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.fastned.const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigFlowResult
    from homeassistant.core import HomeAssistant
    from yarl import URL

BASE = "https://mobile.api.fastned.nl/bff"
PHONE = "+31612345678"
PASSWORD = "Test-pässword 1"
CODE = "482915"
USER_ID = "a81bc81b-dead-4e5d-abff-90865d1e13b1"
OTHER_USER_ID = "c0a8012e-77aa-4c1f-9d0e-5f1b2c3d4e5f"
SERVER_TEXT = f"Server text about {PHONE}"


def id_token(claims: Any) -> str:
    """Return a token with the given claims. Its signature is not valid."""
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode()
    return f"header.{payload.rstrip('=')}.signature"


def token_reply(token: str) -> dict[str, Any]:
    """Return a reply with tokens."""
    return {
        "json": {
            "AuthenticationResult": {
                "AccessToken": "access-value",
                "IdToken": token,
                "RefreshToken": "refresh-value",
                "ExpiresIn": 3600,
                "NewDeviceMetadata": {"DeviceKey": "device-value"},
            }
        }
    }


def error(name: str) -> dict[str, Any]:
    """Return an error reply of Cognito."""
    return {"status": 400, "json": {"__type": name, "message": SERVER_TEXT}}


def challenge(name: str) -> dict[str, Any]:
    """Return a reply that asks for one more step."""
    return {
        "json": {
            "ChallengeName": name,
            "ChallengeParameters": {},
            "Session": "session-value",
        }
    }


class LoginServer:
    """A mocked server with a reply for each step of the login."""

    def __init__(self) -> None:
        """Set the replies of a login that works."""
        self.calls: list[dict[str, Any]] = []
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
            "PASSWORD_VERIFIER": challenge("SMS_MFA"),
            "SMS_MFA": token_reply(id_token({"sub": USER_ID})),
        }

    async def handle(self, method: str, url: URL, data: Any) -> Any:
        """Reply to a request."""
        body = json.loads(data)
        self.calls.append(body)
        reply = self.replies[body.get("ChallengeName") or body["AuthFlow"]]
        return AiohttpClientMockResponse(method, url, **reply)


@pytest.fixture
def server(aioclient_mock: AiohttpClientMocker) -> LoginServer:
    """Return a server on which the login works."""
    mocked = LoginServer()
    aioclient_mock.post(f"{BASE}/pub/auth/amplify", side_effect=mocked.handle)
    aioclient_mock.get(f"{BASE}/v1/sessions/active", status=204)
    aioclient_mock.get(
        f"{BASE}/v1/sessions/history", json={"sessions": [], "hasMore": False}
    )
    return mocked


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    """Add an account entry with old tokens."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Fastned account",
        unique_id=f"account_{USER_ID}",
        data={"tokens": {"access_token": "old"}},
    )
    entry.add_to_hass(hass)
    return entry


async def submit(
    hass: HomeAssistant, result: ConfigFlowResult, user_input: dict[str, str]
) -> ConfigFlowResult:
    """Submit the current step."""
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    await hass.async_block_till_done()
    return result


async def start(hass: HomeAssistant) -> ConfigFlowResult:
    """Start the flow."""
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )


async def sign_in(
    hass: HomeAssistant, result: ConfigFlowResult, phone: str = PHONE
) -> ConfigFlowResult:
    """Submit the phone number and the password."""
    return await submit(hass, result, {"phone": phone, "password": PASSWORD})


def suggested(result: ConfigFlowResult) -> dict[str, Any]:
    """Return the values that the form already shows."""
    schema = result["data_schema"]
    assert schema is not None
    return {
        str(key): key.description["suggested_value"]
        for key in schema.schema
        if key.description and "suggested_value" in key.description
    }


async def test_account_flow_with_sms(hass, server):
    result = await start(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await sign_in(hass, result)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "sms"

    result = await submit(hass, result, {"code": f" {CODE[:3]} {CODE[3:]} "})

    assert server.calls[-1]["ChallengeResponses"]["SMS_MFA_CODE"] == CODE
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Fastned account"
    entry = result["result"]
    assert entry.unique_id == f"account_{USER_ID}"
    assert entry.state is ConfigEntryState.LOADED
    assert "password" not in entry.data
    expires_at = entry.data["tokens"]["expires_at"]
    assert entry.data == {
        "tokens": {
            "access_token": "access-value",
            "id_token": id_token({"sub": USER_ID}),
            "refresh_token": "refresh-value",
            "expires_at": expires_at,
            "device_key": "device-value",
        },
    }
    assert PASSWORD not in json.dumps(dict(entry.data), ensure_ascii=False)


async def test_account_flow_without_sms(hass, server):
    server.replies["PASSWORD_VERIFIER"] = server.replies["SMS_MFA"]

    result = await sign_in(hass, await start(hass))

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_fields_hide_the_password(hass, server):
    result = await start(hass)

    schema = result["data_schema"]
    assert schema is not None
    types = {
        str(key): selector.config["type"] for key, selector in schema.schema.items()
    }
    assert types == {"phone": "tel", "password": "password"}


@pytest.mark.parametrize("phone", ["+31 6 12345678", " +31612345678 "])
async def test_phone_spaces_removed(hass, server, phone):
    result = await sign_in(hass, await start(hass), phone)

    assert result["step_id"] == "sms"
    assert server.calls[0]["AuthParameters"]["USERNAME"] == PHONE


@pytest.mark.parametrize(
    "phone", ["06 12345678", "0612345678", "31612345678", "+0612345678", "+316", ""]
)
async def test_phone_without_country_code(hass, server, phone):
    result = await sign_in(hass, await start(hass), phone)

    assert result["step_id"] == "user"
    assert result["errors"] == {"phone": "invalid_phone"}
    assert suggested(result) == {"phone": phone}
    assert server.calls == []


@pytest.mark.parametrize("name", ["NotAuthorizedException", "UserNotFoundException"])
async def test_wrong_password(hass, server, name):
    server.replies["PASSWORD_VERIFIER"] = error(name)

    result = await sign_in(hass, await start(hass))

    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "invalid_auth"}
    assert suggested(result) == {"phone": PHONE}

    server.replies["PASSWORD_VERIFIER"] = challenge("SMS_MFA")
    assert (await sign_in(hass, result))["step_id"] == "sms"


@pytest.mark.parametrize(
    "reply", [challenge("SOFTWARE_TOKEN_MFA"), error("PasswordResetRequiredException")]
)
async def test_unsupported_login(hass, server, reply):
    server.replies["PASSWORD_VERIFIER"] = reply

    result = await sign_in(hass, await start(hass))

    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "unsupported_login"}


async def test_unsupported_login_after_code(hass, server):
    server.replies["SMS_MFA"] = challenge("DEVICE_SRP_AUTH")
    result = await sign_in(hass, await start(hass))

    result = await submit(hass, result, {"code": CODE})

    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "unsupported_login"}


async def test_cannot_connect_at_sign_in(hass, server):
    server.replies["USER_SRP_AUTH"] = {"status": 500}

    result = await sign_in(hass, await start(hass))

    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}
    assert suggested(result) == {"phone": PHONE}


async def test_cannot_connect_at_code_then_retry(hass, server):
    result = await sign_in(hass, await start(hass))
    working = server.replies["SMS_MFA"]
    server.replies["SMS_MFA"] = {"exc": TimeoutError()}

    result = await submit(hass, result, {"code": CODE})

    assert result["step_id"] == "sms"
    assert result["errors"] == {"base": "cannot_connect"}

    server.replies["SMS_MFA"] = working
    result = await submit(hass, result, {"code": CODE})

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_wrong_code(hass, server):
    result = await sign_in(hass, await start(hass))
    working = server.replies["SMS_MFA"]
    server.replies["SMS_MFA"] = error("CodeMismatchException")

    result = await submit(hass, result, {"code": CODE})

    assert result["step_id"] == "sms"
    assert result["errors"] == {"code": "invalid_code"}

    server.replies["SMS_MFA"] = working
    result = await submit(hass, result, {"code": CODE})

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize("code", ["", "  ", "12a456"])
async def test_code_that_is_not_a_number(hass, server, code):
    result = await sign_in(hass, await start(hass))
    calls = len(server.calls)

    result = await submit(hass, result, {"code": code})

    assert result["step_id"] == "sms"
    assert result["errors"] == {"code": "invalid_code"}
    assert len(server.calls) == calls


@pytest.mark.parametrize("name", ["NotAuthorizedException", "ExpiredCodeException"])
async def test_expired_login_goes_back_to_sign_in(hass, server, name):
    result = await sign_in(hass, await start(hass))
    working = server.replies["SMS_MFA"]
    server.replies["SMS_MFA"] = error(name)

    result = await submit(hass, result, {"code": CODE})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "code_expired"}
    assert suggested(result) == {"phone": PHONE}

    server.replies["SMS_MFA"] = working
    result = await sign_in(hass, result)
    assert result["step_id"] == "sms"
    assert result["errors"] == {}
    result = await submit(hass, result, {"code": CODE})
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    "token",
    [
        "no-dots",
        "header.***.signature",
        "header.AAAA.signature",
        id_token([]),
        id_token({}),
        id_token({"sub": 5}),
        id_token({"sub": ""}),
    ],
)
async def test_unusable_id_token(hass, server, token):
    server.replies["PASSWORD_VERIFIER"] = token_reply(token)

    result = await sign_in(hass, await start(hass))

    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}


async def test_same_account_aborts(hass, server, entry):
    result = await sign_in(hass, await start(hass))

    result = await submit(hass, result, {"code": CODE})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_flow_does_not_keep_the_password(hass, server):
    result = await sign_in(hass, await start(hass))

    flow = hass.config_entries.flow._progress[result["flow_id"]]
    assert PASSWORD not in repr(vars(flow))


async def test_reauth_updates_tokens(hass, server, entry):
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"

    result = await sign_in(hass, result)
    assert result["step_id"] == "sms"
    result = await submit(hass, result, {"code": CODE})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["tokens"]["access_token"] == "access-value"
    assert entry.state is ConfigEntryState.LOADED
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_reauth_other_account_aborts(hass, server, entry):
    server.replies["SMS_MFA"] = token_reply(id_token({"sub": OTHER_USER_ID}))
    result = await sign_in(hass, await entry.start_reauth_flow(hass))

    result = await submit(hass, result, {"code": CODE})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert entry.data["tokens"] == {"access_token": "old"}


async def test_reauth_errors_stay_in_reauth(hass, server, entry):
    result = await entry.start_reauth_flow(hass)
    server.replies["SMS_MFA"] = error("NotAuthorizedException")

    result = await sign_in(hass, result, "0612345678")
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"phone": "invalid_phone"}

    result = await submit(hass, await sign_in(hass, result), {"code": CODE})
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "code_expired"}


async def test_no_secret_in_logs(hass, server, caplog):
    caplog.set_level(logging.DEBUG)
    result = await sign_in(hass, await start(hass))
    working = server.replies["SMS_MFA"]
    server.replies["SMS_MFA"] = error("CodeMismatchException")
    result = await submit(hass, result, {"code": CODE})
    server.replies["SMS_MFA"] = working
    await submit(hass, result, {"code": CODE})

    for secret in (PHONE, PASSWORD, CODE, USER_ID, "-value"):
        assert secret not in caplog.text


def test_texts_are_complete():
    folder = "custom_components/fastned"
    with open(f"{folder}/strings.json") as file:
        strings = json.load(file)
    with open(f"{folder}/translations/en.json") as file:
        assert json.load(file) == strings
    config = strings["config"]
    assert set(config["step"]) == {"user", "sms", "reauth_confirm"}
    assert set(config["error"]) == {
        *("cannot_connect", "invalid_phone", "invalid_auth", "invalid_code"),
        *("code_expired", "unsupported_login"),
    }
    assert set(config["abort"]) == {
        *("already_configured", "reauth_successful", "wrong_account"),
    }
