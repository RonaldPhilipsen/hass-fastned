"""Tests for the Fastned login."""

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import threading
import time
import traceback
from typing import TYPE_CHECKING, Any

import aiohttp
import pytest
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.fastned import auth as auth_module
from custom_components.fastned.api import FastnedAuthError, FastnedConnectionError
from custom_components.fastned.auth import (
    SRP_N,
    FastnedAuth,
    InvalidCode,
    InvalidCredentials,
    SmsChallenge,
    Tokens,
    srp_proof,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from freezegun.api import FrozenDateTimeFactory
    from homeassistant.core import HomeAssistant
    from yarl import URL

URL_AUTH = "https://mobile.api.fastned.nl/bff/pub/auth/amplify"
CLIENT_ID = "1inq8fag2ao5jdcfc6m440qcft"
POOL = "EmyVnOjrP"
PHONE = "+31612345678"
PASSWORD = "Test-pässword 1"
USER_ID = "a81bc81b-dead-4e5d-abff-90865d1e13b1"
SMS_CODE = "123456"
SMS_SESSION = "sms-session-value"
SERVER_TEXT = "Text from the server about +31612345678"
NOW = "2026-12-05 03:05:09+00:00"
TIMESTAMP = "Sat Dec 5 03:05:09 UTC 2026"
SECRET_BLOCK = base64.b64encode(b"fixed secret block for the test").decode()


def error(name: str, status: int = 400) -> dict[str, Any]:
    """Return an error reply of Cognito."""
    return {"status": status, "json": {"__type": name, "message": SERVER_TEXT}}


def token_reply(number: int, **extra: Any) -> dict[str, Any]:
    """Return a reply with tokens. The number makes the tokens different."""
    result = {
        "AccessToken": f"access-value-{number}",
        "IdToken": f"id-value-{number}",
        "ExpiresIn": 3600,
        "TokenType": "Bearer",
    }
    return {"json": {"AuthenticationResult": result | extra, "ChallengeParameters": {}}}


LOGIN_REPLY = token_reply(
    1,
    RefreshToken="refresh-value-1",
    NewDeviceMetadata={"DeviceKey": "device-value", "DeviceGroupKey": "group"},
)
SMS_REPLY = {
    "json": {
        "ChallengeName": "SMS_MFA",
        "ChallengeParameters": {"CODE_DELIVERY_DESTINATION": "+*******5678"},
        "Session": SMS_SESSION,
    }
}


def signed_bytes(number: int) -> bytes:
    """Return the bytes of a positive number as a signed big-endian integer."""
    text = f"{number:x}"
    if len(text) % 2:
        text = f"0{text}"
    elif text[0] in "89abcdef":
        text = f"00{text}"
    return bytes.fromhex(text)


def sha(*parts: bytes) -> bytes:
    """Return the SHA-256 hash of the joined parts."""
    return hashlib.sha256(b"".join(parts)).digest()


class CognitoServer:
    """The server half of the login. It knows a verifier, not the password."""

    def __init__(self) -> None:
        """Make a verifier for the password."""
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.replies: dict[str, dict[str, Any]] = {
            "PASSWORD_VERIFIER": SMS_REPLY,
            "SMS_MFA": LOGIN_REPLY,
            "REFRESH_TOKEN_AUTH": token_reply(2),
        }
        self.salt = 0xF3A1C49BE0725D8816B7E2904CD35FA1
        self.secret = 0x5D3C9A7E11F04B2688C3E95A7D0146BF
        x = self._number(
            signed_bytes(self.salt), sha(f"{POOL}{USER_ID}:{PASSWORD}".encode())
        )
        self.verifier = pow(2, x, SRP_N)
        k = self._number(signed_bytes(SRP_N), b"\x02")
        self.b_public = (k * self.verifier + pow(2, self.secret, SRP_N)) % SRP_N
        self.a_public = 0

    @staticmethod
    def _number(*parts: bytes) -> int:
        return int(sha(*parts).hex(), 16)

    async def handle(self, method: str, url: URL, data: Any) -> Any:
        """Reply to a request."""
        body = json.loads(data)
        step = body.get("ChallengeName") or body["AuthFlow"]
        self.calls.append((step, body))
        reply = self.replies.get(step) or self._srp_reply(body)
        if step == "PASSWORD_VERIFIER" and not self._proof_is_valid(body):
            reply = error("NotAuthorizedException")
        # Let other tasks run, as a real request does.
        await asyncio.sleep(0)
        return AiohttpClientMockResponse(method, url, **reply)

    def _srp_reply(self, body: dict[str, Any]) -> dict[str, Any]:
        self.a_public = int(body["AuthParameters"]["SRP_A"], 16)
        return {
            "json": {
                "ChallengeName": "PASSWORD_VERIFIER",
                "ChallengeParameters": {
                    "SALT": f"{self.salt:x}",
                    "SECRET_BLOCK": SECRET_BLOCK,
                    "SRP_B": f"{self.b_public:x}",
                    "USERNAME": USER_ID,
                    "USER_ID_FOR_SRP": USER_ID,
                },
            }
        }

    def _proof_is_valid(self, body: dict[str, Any]) -> bool:
        answers = body["ChallengeResponses"]
        u = self._number(signed_bytes(self.a_public), signed_bytes(self.b_public))
        shared = pow(self.a_public * pow(self.verifier, u, SRP_N), self.secret, SRP_N)
        prk = hmac.digest(signed_bytes(u), signed_bytes(shared), "sha256")
        key = hmac.digest(prk, b"Caldera Derived Key\x01", "sha256")[:16]
        message = (
            f"{POOL}{USER_ID}".encode()
            + base64.b64decode(answers["PASSWORD_CLAIM_SECRET_BLOCK"])
            + answers["TIMESTAMP"].encode()
        )
        expected = base64.b64encode(hmac.digest(key, message, "sha256")).decode()
        return answers["PASSWORD_CLAIM_SIGNATURE"] == expected

    def steps(self) -> list[str]:
        """Return the names of the steps that the client did."""
        return [step for step, _ in self.calls]


@pytest.fixture
def server(aioclient_mock: AiohttpClientMocker) -> CognitoServer:
    """Return a server that does its half of the login."""
    cognito = CognitoServer()
    aioclient_mock.post(URL_AUTH, side_effect=cognito.handle)
    return cognito


@pytest.fixture
def now(freezer: FrozenDateTimeFactory) -> FrozenDateTimeFactory:
    """Stop the clock."""
    freezer.move_to(NOW)
    return freezer


@pytest.fixture
def make_auth(hass: HomeAssistant, now: Any) -> Callable[..., FastnedAuth]:
    """Return a function that makes a login client."""

    def make(*args: Any, **kwargs: Any) -> FastnedAuth:
        return FastnedAuth(async_get_clientsession(hass), *args, **kwargs)

    return make


@pytest.fixture
def tokens(now: FrozenDateTimeFactory) -> Tokens:
    """Return tokens that expire in one hour."""
    return Tokens(
        access_token="access-value-1",
        id_token="id-value-1",
        refresh_token="refresh-value-1",
        expires_at=time.time() + 3600,
        device_key="device-value",
    )


def test_modulus_is_group_15():
    """Compare the modulus with the formula in RFC 3526, which uses pi."""
    one = 1 << (2942 + 64)

    def arctan_of_inverse(value: int) -> int:
        term = one // value
        total, divisor, sign = term, 3, -1
        while term:
            term //= value * value
            total += sign * (term // divisor)
            divisor, sign = divisor + 2, -sign
        return total

    pi = (16 * arctan_of_inverse(5) - 4 * arctan_of_inverse(239)) >> 64

    assert 2**3072 - 2**3008 - 1 + 2**64 * (pi + 1690314) == SRP_N


def test_modulus_is_safe_prime():
    # A Fermat test. The formula above already fixes the exact number.
    half = (SRP_N - 1) // 2
    assert pow(3, SRP_N - 1, SRP_N) == 1
    assert pow(3, half - 1, half) == 1


@pytest.mark.parametrize(
    ("salt", "b_exponent", "top_bit", "proof"),
    [
        # The first bit of the salt and of B is set, so both get a zero byte.
        (
            "f3a1c49be0725d8816b7e2904cd35fa1",
            0x9B1D6F2C84E07A35C1F84634,
            1,
            "Ay6j/gLS9p9CVJ66HILHT6p/CwyizU56BHEkTPH4n/8=",
        ),
        (
            "4c0d9e71b52f88a3166de0f7b92c4a5",
            0x9B1D6F2C84E07A35C1F8462E,
            0,
            "eBkoehYvfr1r+0z4eDMsNBsDv+NqvunTWFpzDujc/UY=",
        ),
    ],
)
def test_proof_matches_pycognito(salt, b_exponent, top_bit, proof):
    """Compare with proofs that pycognito calculated from the same values."""
    b_public = pow(3, b_exponent, SRP_N)
    assert b_public >> 3071 == top_bit

    assert (
        srp_proof(
            password=PASSWORD,
            a=0x6D1F0C93AB7E52480FD1B6C3E9A7254C8B30F7E2D95A1C64B8E3F0279AD6C51,
            b_public=b_public,
            salt=int(salt, 16),
            user_id=USER_ID,
            secret_block=base64.b64decode(SECRET_BLOCK),
            timestamp=TIMESTAMP,
        )
        == proof
    )


async def test_large_calculations_leave_the_event_loop_free(
    make_auth, server, monkeypatch
):
    """These powers take more than 0.1 seconds on a small computer."""
    threads = []

    def recorded_pow(*args: int) -> int:
        threads.append(threading.get_ident())
        return pow(*args)

    monkeypatch.setattr(auth_module, "pow", recorded_pow, raising=False)
    assert isinstance(await make_auth().sign_in(PHONE, PASSWORD), SmsChallenge)
    assert threads
    assert threading.get_ident() not in threads


async def test_srp_proof_is_accepted_by_server(make_auth, server, aioclient_mock):
    result = await make_auth().sign_in(PHONE, PASSWORD)

    assert result == SmsChallenge(session=SMS_SESSION, username=USER_ID)
    assert server.steps() == ["USER_SRP_AUTH", "PASSWORD_VERIFIER"]
    start, proof = (body for _, body in server.calls)
    assert start["ClientId"] == proof["ClientId"] == CLIENT_ID
    assert start["AuthParameters"]["USERNAME"] == PHONE
    assert proof["ChallengeResponses"]["USERNAME"] == USER_ID
    assert proof["ChallengeResponses"]["TIMESTAMP"] == TIMESTAMP
    assert [call[3] for call in aioclient_mock.mock_calls] == [
        {
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": f"AWSCognitoIdentityProviderService.{action}",
        }
        for action in ("InitiateAuth", "RespondToAuthChallenge")
    ]


async def test_private_value_is_new_for_each_sign_in(make_auth, server):
    auth = make_auth()
    await auth.sign_in(PHONE, PASSWORD)
    await auth.sign_in(PHONE, PASSWORD)

    first, second = (
        body["AuthParameters"]["SRP_A"]
        for step, body in server.calls
        if step == "USER_SRP_AUTH"
    )
    assert first != second


async def test_wrong_password(make_auth, server):
    with pytest.raises(InvalidCredentials):
        await make_auth().sign_in(PHONE, "wrong")


@pytest.mark.parametrize("step", ["USER_SRP_AUTH", "PASSWORD_VERIFIER"])
@pytest.mark.parametrize(
    "name",
    [
        "NotAuthorizedException",
        "UserNotFoundException",
        "com.amazonaws.cognito#UserNotFoundException",
    ],
)
async def test_rejected_sign_in(make_auth, server, step, name):
    server.replies[step] = error(name)

    with pytest.raises(InvalidCredentials):
        await make_auth().sign_in(PHONE, PASSWORD)


async def test_sign_in_without_sms(make_auth, server, tokens):
    server.replies["PASSWORD_VERIFIER"] = LOGIN_REPLY
    updates: list[Tokens] = []
    auth = make_auth(on_update=updates.append)

    assert await auth.sign_in(PHONE, PASSWORD) == tokens
    assert updates == [tokens]
    assert await auth.get_token() == "id-value-1"


async def test_sms_challenge_then_tokens(make_auth, server, tokens):
    updates: list[Tokens] = []
    auth = make_auth(on_update=updates.append)
    challenge = await auth.sign_in(PHONE, PASSWORD)
    assert updates == []

    assert await auth.confirm_sms(challenge, SMS_CODE) == tokens

    assert updates == [tokens]
    assert await auth.get_token() == "id-value-1"
    assert server.calls[-1] == (
        "SMS_MFA",
        {
            "ClientId": CLIENT_ID,
            "ChallengeName": "SMS_MFA",
            "ChallengeResponses": {"SMS_MFA_CODE": SMS_CODE, "USERNAME": USER_ID},
            "Session": SMS_SESSION,
        },
    )


async def test_wrong_code(make_auth, server):
    server.replies["SMS_MFA"] = error("CodeMismatchException")

    with pytest.raises(InvalidCode):
        await make_auth().confirm_sms(SmsChallenge(SMS_SESSION, USER_ID), SMS_CODE)


async def test_expired_code(make_auth, server):
    server.replies["SMS_MFA"] = error("ExpiredCodeException")

    with pytest.raises(FastnedAuthError) as raised:
        await make_auth().confirm_sms(SmsChallenge(SMS_SESSION, USER_ID), SMS_CODE)

    # A new code is necessary, so the user cannot enter this one again.
    assert raised.type is FastnedAuthError


@pytest.mark.parametrize(
    ("step", "name"),
    [
        ("USER_SRP_AUTH", "NEW_PASSWORD_REQUIRED"),
        ("PASSWORD_VERIFIER", "SOFTWARE_TOKEN_MFA"),
        ("SMS_MFA", "DEVICE_SRP_AUTH"),
    ],
)
async def test_other_challenge(make_auth, server, step, name):
    server.replies[step] = {
        "json": {"ChallengeName": name, "ChallengeParameters": {}, "Session": "s"}
    }
    auth = make_auth()

    with pytest.raises(FastnedAuthError, match=name):
        await auth.confirm_sms(await auth.sign_in(PHONE, PASSWORD), SMS_CODE)


async def test_other_error_shows_only_its_name(make_auth, server):
    server.replies["USER_SRP_AUTH"] = error("a.b#PasswordResetRequiredException")

    with pytest.raises(FastnedAuthError) as caught:
        await make_auth().sign_in(PHONE, PASSWORD)

    assert type(caught.value) is FastnedAuthError
    assert "PasswordResetRequiredException" in str(caught.value)
    assert SERVER_TEXT not in str(caught.value)


@pytest.mark.parametrize("b_public", [0, SRP_N, 2 * SRP_N, -1])
async def test_unsafe_server_value(make_auth, server, b_public):
    server.b_public = b_public

    with pytest.raises(FastnedConnectionError):
        await make_auth().sign_in(PHONE, PASSWORD)

    assert server.steps() == ["USER_SRP_AUTH"]


async def test_zero_u_is_rejected(make_auth, server, monkeypatch):
    monkeypatch.setattr(auth_module, "_hash", lambda data: bytes(32))

    with pytest.raises(FastnedConnectionError):
        await make_auth().sign_in(PHONE, PASSWORD)

    assert server.steps() == ["USER_SRP_AUTH"]


async def test_get_token_refreshes_60_s_before_expiry(make_auth, server, tokens, now):
    updates: list[Tokens] = []
    auth = make_auth(tokens, updates.append)

    now.tick(3539)
    assert await auth.get_token() == "id-value-1"
    assert server.calls == []

    now.tick(1)
    assert await auth.get_token() == "id-value-2"
    assert server.calls == [
        (
            "REFRESH_TOKEN_AUTH",
            {
                "AuthFlow": "REFRESH_TOKEN_AUTH",
                "ClientId": CLIENT_ID,
                "AuthParameters": {
                    "REFRESH_TOKEN": "refresh-value-1",
                    "DEVICE_KEY": "device-value",
                },
            },
        )
    ]
    assert [update.expires_at for update in updates] == [time.time() + 3600]


async def test_force_refresh(make_auth, server, tokens):
    auth = make_auth(tokens)

    assert await auth.get_token(force_refresh=True) == "id-value-2"
    assert server.steps() == ["REFRESH_TOKEN_AUTH"]


def signed(**claims: Any) -> str:
    """Return an id token with the given claims. Its signature is not valid."""
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode()
    return f"header.{payload.rstrip('=')}.signature"


@pytest.mark.parametrize(
    ("claims", "lifetime"),
    [
        # The clock of the server can differ, so only the difference counts.
        ({"iat": 1000, "exp": 1900}, 900),
        ({"exp": 1900}, 3600),
        ({"iat": 1000, "exp": "soon"}, 3600),
        ({"iat": 1000, "exp": 1000}, 3600),
        ({"iat": 0, "exp": float("nan")}, 3600),
        ({"iat": 0, "exp": float("inf")}, 3600),
    ],
)
async def test_lifetime_of_the_id_token(make_auth, server, tokens, claims, lifetime):
    server.replies["REFRESH_TOKEN_AUTH"] = token_reply(2, IdToken=signed(**claims))
    updates: list[Tokens] = []

    await make_auth(tokens, updates.append).get_token(force_refresh=True)

    assert updates[0].expires_at == time.time() + lifetime


async def test_refresh_without_device_key(make_auth, server, tokens):
    auth = make_auth(Tokens.from_dict(tokens.as_dict() | {"device_key": None}))

    await auth.get_token(force_refresh=True)

    parameters = server.calls[0][1]["AuthParameters"]
    assert parameters == {"REFRESH_TOKEN": "refresh-value-1"}


@pytest.mark.parametrize("force", [False, True])
async def test_parallel_get_token_refreshes_once(make_auth, server, tokens, now, force):
    auth = make_auth(tokens)
    if not force:
        now.tick(3600)

    results = await asyncio.gather(*(auth.get_token(force) for _ in range(5)))

    assert results == ["id-value-2"] * 5
    assert server.steps() == ["REFRESH_TOKEN_AUTH"]


async def test_refresh_keeps_old_refresh_token_when_none_returned(
    make_auth, server, tokens
):
    updates: list[Tokens] = []
    auth = make_auth(tokens, updates.append)

    await auth.get_token(force_refresh=True)

    assert updates[0].refresh_token == "refresh-value-1"
    assert updates[0].device_key == "device-value"
    assert updates[0].id_token == "id-value-2"


async def test_refresh_stores_new_refresh_token(make_auth, server, tokens):
    server.replies["REFRESH_TOKEN_AUTH"] = token_reply(
        2, RefreshToken="refresh-value-2"
    )
    updates: list[Tokens] = []

    await make_auth(tokens, updates.append).get_token(force_refresh=True)

    assert updates[0].refresh_token == "refresh-value-2"


async def test_rejected_refresh_raises_auth_error(make_auth, server, tokens):
    server.replies["REFRESH_TOKEN_AUTH"] = error("NotAuthorizedException")
    updates: list[Tokens] = []

    with pytest.raises(FastnedAuthError) as caught:
        await make_auth(tokens, updates.append).get_token(force_refresh=True)

    assert not isinstance(caught.value, InvalidCredentials)
    assert updates == []


async def test_get_token_without_login(make_auth):
    with pytest.raises(FastnedAuthError):
        await make_auth().get_token()


@pytest.mark.parametrize("failure", [TimeoutError(), aiohttp.ClientError()])
async def test_network_failure_in_refresh_raises_connection_error(
    make_auth, aioclient_mock, tokens, failure
):
    aioclient_mock.post(URL_AUTH, exc=failure)
    auth = make_auth(tokens)

    with pytest.raises(FastnedConnectionError):
        await auth.get_token(force_refresh=True)

    # The old token stays usable.
    assert await auth.get_token() == "id-value-1"


@pytest.mark.parametrize(
    "reply",
    [
        error("TooManyRequestsException"),
        error("TooManyRequestsException", 429),
        error("LimitExceededException"),
        error("ThrottlingException"),
        error("RequestTimeoutException", 408),
        error("RequestAbortedException"),
        error("InternalErrorException", 500),
        error("NotAuthorizedException", 503),
        {"status": 400, "text": "<html>"},
        {"status": 400, "json": {"message": SERVER_TEXT}},
        {"status": 400, "json": {"__type": SERVER_TEXT}},
        {"status": 400, "json": []},
        {"status": 403},
        {"text": "not json"},
        {"response": b"\xff\xfe"},
        {"json": []},
        {"json": {}},
        {"json": {"AuthenticationResult": {}}},
        token_reply(2, AccessToken=None),
        token_reply(2, ExpiresIn="soon"),
    ],
)
async def test_unusable_reply_raises_connection_error(make_auth, server, tokens, reply):
    server.replies["REFRESH_TOKEN_AUTH"] = reply
    updates: list[Tokens] = []

    with pytest.raises(FastnedConnectionError) as caught:
        await make_auth(tokens, updates.append).get_token(force_refresh=True)

    assert SERVER_TEXT not in "".join(traceback.format_exception(caught.value))
    assert updates == []


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_redirect_is_not_followed(
    make_auth, server, aioclient_mock, monkeypatch, status
):
    """A redirect must not send the login data to another address."""
    follows: list[bool] = []
    match_request = aioclient_mock.match_request

    async def spy(*args: Any, allow_redirects: bool = True, **kwargs: Any) -> Any:
        follows.append(allow_redirects)
        return await match_request(*args, **kwargs)

    monkeypatch.setattr(aioclient_mock, "match_request", spy)
    # The reply looks like a rejection, but the status is more important.
    server.replies["USER_SRP_AUTH"] = error("NotAuthorizedException", status)

    with pytest.raises(FastnedConnectionError):
        await make_auth().sign_in(PHONE, PASSWORD)

    assert follows == [False]


async def test_login_without_refresh_token_raises_connection_error(make_auth, server):
    server.replies["PASSWORD_VERIFIER"] = token_reply(1)

    with pytest.raises(FastnedConnectionError):
        await make_auth().sign_in(PHONE, PASSWORD)


def test_tokens_round_trip(tokens):
    data = json.loads(json.dumps(tokens.as_dict()))

    assert Tokens.from_dict(data) == tokens


def test_repr_hides_secrets(tokens):
    challenge = SmsChallenge(SMS_SESSION, USER_ID)

    assert "value" not in repr(tokens)
    assert SMS_SESSION not in repr(challenge)
    assert USER_ID not in repr(challenge)


async def test_no_secret_in_logs(caplog, make_auth, server):
    caplog.set_level(logging.DEBUG)
    auth = make_auth()
    challenge = await auth.sign_in(PHONE, PASSWORD)
    await auth.confirm_sms(challenge, SMS_CODE)
    await auth.get_token(force_refresh=True)

    failures = []
    for step, name, call in (
        ("USER_SRP_AUTH", "OtherException", lambda: auth.sign_in(PHONE, PASSWORD)),
        (
            "SMS_MFA",
            "CodeMismatchException",
            lambda: auth.confirm_sms(challenge, SMS_CODE),
        ),
        ("REFRESH_TOKEN_AUTH", "NotAuthorizedException", lambda: auth.get_token(True)),
    ):
        server.replies[step] = error(name)
        with pytest.raises(FastnedAuthError) as caught:
            await call()
        failures += traceback.format_exception(caught.value)

    # Source lines in a traceback show names, not values.
    output = caplog.text + "".join(failures)
    for secret in (PHONE, PASSWORD, USER_ID, SMS_CODE, SMS_SESSION, "-value-"):
        assert secret not in output
