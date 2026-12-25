"""Login to a Fastned account.

Fastned uses AWS Cognito. The password never leaves this module: the client
proves with SRP (Secure Remote Password) that it knows the password.
"""

import asyncio
import base64
import hashlib
import hmac
import json
import math
import secrets
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import aiohttp

from .api import FastnedAuthError, FastnedConnectionError
from .const import (
    API_TOKEN,
    AUTH_CLIENT_ID,
    AUTH_POOL,
    AUTH_URL,
    REQUEST_TIMEOUT,
    TOKEN_REFRESH_MARGIN,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping

# The 3072-bit group of RFC 5054. Cognito uses it with 2 as the generator.
SRP_N = int(
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74"
    "020BBEA63B139B22514A08798E3404DDEF9519B3CD3A431B302B0A6DF25F1437"
    "4FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF05"
    "98DA48361C55D39A69163FA8FD24CF5F83655D23DCA3AD961C62F356208552BB"
    "9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF695581718"
    "3995497CEA956AE515D2261898FA051015728E5A8AAAC42DAD33170D04507A33"
    "A85521ABDF1CBA64ECFB850458DBEF0A8AEA71575D060C7DB3970F85A6E1E4C7"
    "ABF5AE8CDB0933D71E8C94E04A25619DCEE3D2261AD2EE6BF12FFA06D98A0864"
    "D87602733EC86A64521F2B18177B200CBBE117577A615D6C770988C0BAD946E2"
    "08E24FA074E5AB3143DB5BFCE0FD108E4B82D120A93AD2CAFFFFFFFFFFFFFFFF",
    16,
)
SRP_G = 2
SRP_PRIVATE_BITS = 1024

# English names. The names of strftime depend on the locale.
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

# Errors of Cognito that say nothing about the login of the user.
TEMPORARY_ERRORS = {
    "LimitExceededException",
    "RequestAbortedException",
    "RequestTimeoutException",
    "ThrottlingException",
    "TooManyRequestsException",
}


class InvalidCredentials(FastnedAuthError):
    """The phone number or the password is wrong."""


class InvalidCode(FastnedAuthError):
    """The code from the text message is wrong."""


class UnsupportedChallenge(FastnedAuthError):
    """The server asks for a login step that this module does not know."""


@dataclass(frozen=True)
class Tokens:
    """The tokens of a login. The repr hides the secret values."""

    access_token: str = field(repr=False)
    id_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_at: float
    device_key: str | None = field(repr=False)

    def as_dict(self) -> dict[str, Any]:
        """Return the tokens as data for storage."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Tokens:
        """Return the tokens from stored data."""
        return cls(
            access_token=data["access_token"],
            id_token=data["id_token"],
            refresh_token=data["refresh_token"],
            expires_at=data["expires_at"],
            device_key=data["device_key"],
        )


@dataclass(frozen=True)
class SmsChallenge:
    """A login that waits for the code from the text message."""

    session: str = field(repr=False)
    username: str = field(repr=False)


class FastnedAuth:
    """Sign in to Fastned and keep the tokens valid."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        tokens: Tokens | None = None,
        on_update: Callable[[Tokens], None] | None = None,
    ) -> None:
        """Store the HTTP session and the tokens.

        The client calls on_update each time it gets new tokens.
        """
        self._session = session
        self._tokens = tokens
        self._on_update = on_update
        self._refresh_lock = asyncio.Lock()

    async def sign_in(self, phone: str, password: str) -> Tokens | SmsChallenge:
        """Start a login. The result is a challenge if a code is necessary."""
        rejections = {
            "NotAuthorizedException": InvalidCredentials,
            "UserNotFoundException": InvalidCredentials,
        }
        a = secrets.randbits(SRP_PRIVATE_BITS)
        # The large powers block the event loop too long on a small computer.
        a_public = await asyncio.to_thread(pow, SRP_G, a, SRP_N)
        reply = await self._call(
            "InitiateAuth",
            {
                "AuthFlow": "USER_SRP_AUTH",
                "AuthParameters": {
                    "USERNAME": phone,
                    "SRP_A": f"{a_public:x}",
                },
            },
            rejections,
        )
        _expect_challenge(reply, "PASSWORD_VERIFIER")
        with _parse_errors():
            parameters = reply["ChallengeParameters"]
            user_id = _text(parameters["USER_ID_FOR_SRP"])
            timestamp = _timestamp(datetime.now(UTC))
            answer = {
                "USERNAME": user_id,
                "PASSWORD_CLAIM_SECRET_BLOCK": parameters["SECRET_BLOCK"],
                "PASSWORD_CLAIM_SIGNATURE": await asyncio.to_thread(
                    srp_proof,
                    password=password,
                    a=a,
                    b_public=int(parameters["SRP_B"], 16),
                    salt=int(parameters["SALT"], 16),
                    user_id=user_id,
                    secret_block=base64.b64decode(parameters["SECRET_BLOCK"]),
                    timestamp=timestamp,
                ),
                "TIMESTAMP": timestamp,
            }

        reply = await self._answer(
            "PASSWORD_VERIFIER", answer, reply.get("Session"), rejections
        )
        if "AuthenticationResult" in reply:
            return self._store(reply)
        _expect_challenge(reply, "SMS_MFA")
        with _parse_errors():
            return SmsChallenge(session=_text(reply["Session"]), username=user_id)

    async def confirm_sms(self, challenge: SmsChallenge, code: str) -> Tokens:
        """Finish a login with the code from the text message."""
        reply = await self._answer(
            "SMS_MFA",
            {"USERNAME": challenge.username, "SMS_MFA_CODE": code},
            challenge.session,
            # An expired code gives a plain error: a new sign-in is necessary.
            {"CodeMismatchException": InvalidCode},
        )
        return self._store(reply)

    async def get_token(self, force_refresh: bool = False) -> str:
        """Return a valid token for requests to the Fastned server."""
        before = self._tokens
        async with self._refresh_lock:
            tokens = self._tokens
            if tokens is None:
                raise FastnedAuthError("There is no Fastned login")
            # Another call can get new tokens while this call waits for the lock.
            if tokens is before and (
                force_refresh or time.time() >= tokens.expires_at - TOKEN_REFRESH_MARGIN
            ):
                tokens = await self._refresh(tokens)
        return getattr(tokens, API_TOKEN)

    async def _refresh(self, tokens: Tokens) -> Tokens:
        """Get new tokens with the refresh token."""
        parameters = {"REFRESH_TOKEN": tokens.refresh_token}
        if tokens.device_key:
            parameters["DEVICE_KEY"] = tokens.device_key
        reply = await self._call(
            "InitiateAuth",
            {"AuthFlow": "REFRESH_TOKEN_AUTH", "AuthParameters": parameters},
        )
        return self._store(reply, tokens)

    def _store(self, reply: dict[str, Any], old: Tokens | None = None) -> Tokens:
        """Keep the tokens of a reply.

        The reply to a refresh can leave out the refresh token and the device key.
        """
        if "AuthenticationResult" not in reply:
            _expect_challenge(reply, None)
        with _parse_errors():
            result = reply["AuthenticationResult"]
            refresh_token = result.get("RefreshToken")
            device_key = (result.get("NewDeviceMetadata") or {}).get("DeviceKey")
            if old:
                refresh_token = refresh_token or old.refresh_token
                device_key = device_key or old.device_key
            tokens = Tokens(
                access_token=_text(result["AccessToken"]),
                id_token=_text(result["IdToken"]),
                refresh_token=_text(refresh_token),
                expires_at=time.time() + float(result["ExpiresIn"]),
                device_key=device_key,
            )
        # ExpiresIn is for the access token. The token in use can have another end.
        if lifetime := _lifetime(getattr(tokens, API_TOKEN)):
            tokens = replace(tokens, expires_at=time.time() + lifetime)
        self._tokens = tokens
        if self._on_update:
            self._on_update(tokens)
        return tokens

    async def _answer(
        self,
        challenge: str,
        answer: dict[str, str],
        session: str | None,
        rejections: Mapping[str, type[FastnedAuthError]],
    ) -> dict[str, Any]:
        """Answer a challenge of Cognito."""
        body: dict[str, Any] = {
            "ChallengeName": challenge,
            "ChallengeResponses": answer,
        }
        if session:
            body["Session"] = session
        return await self._call("RespondToAuthChallenge", body, rejections)

    async def _call(
        self,
        action: str,
        body: dict[str, Any],
        rejections: Mapping[str, type[FastnedAuthError]] | None = None,
    ) -> dict[str, Any]:
        """Send a request to Cognito and return the JSON reply.

        The table of rejections gives the exception for the name of an error.
        """
        try:
            async with self._session.post(
                AUTH_URL,
                data=json.dumps({"ClientId": AUTH_CLIENT_ID, **body}),
                headers={
                    "Content-Type": "application/x-amz-json-1.1",
                    "X-Amz-Target": f"AWSCognitoIdentityProviderService.{action}",
                },
                # A redirect must not send the login data to another address.
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
            ) as response:
                status = response.status
                if 300 <= status < 400 or status >= 500:
                    raise FastnedConnectionError(
                        f"Fastned login replied with status {status}"
                    )
                with _parse_errors():
                    reply = await response.json(content_type=None)
        except (TimeoutError, aiohttp.ClientError) as err:
            raise FastnedConnectionError("Cannot connect to the Fastned login") from err

        with _parse_errors():
            if not isinstance(reply, dict):
                raise TypeError("Expected an object")
            if status == 200:
                return reply
            error = _name(reply["__type"].rpartition("#")[2])
        # The message of the server can hold personal data. Use only the name.
        if error in TEMPORARY_ERRORS:
            raise FastnedConnectionError(f"Fastned login is busy: {error}")
        error_class = (rejections or {}).get(error, FastnedAuthError)
        raise error_class(f"Fastned rejected the login: {error}")


def read_user_id(id_token: str) -> str:
    """Return the id of the user, which is the "sub" claim of the id token.

    There is no check of the signature. Use this only for a token that comes
    directly from the login server.
    """
    with _parse_errors():
        user_id = _text(_claims(id_token)["sub"])
        if not user_id:
            raise ValueError("Expected an id")
    return user_id


def _claims(token: str) -> Any:  # noqa: ANN401 - a value from the server
    """Return the content of a token (JWT) without a check of its signature."""
    _, payload, _ = token.split(".")
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def _lifetime(token: str) -> float | None:
    """Return the seconds that a new token is valid, or None if it does not say.

    Both times come from the server, so a wrong clock here has no effect.
    """
    try:
        claims = _claims(token)
        lifetime = float(claims["exp"] - claims["iat"])
    except KeyError, OverflowError, TypeError, ValueError:
        return None
    return lifetime if math.isfinite(lifetime) and lifetime > 0 else None


@contextmanager
def _parse_errors() -> Generator[None]:
    """Turn the errors of an unexpected reply into a connection error.

    The original error can hold a part of the reply, so it is left out.
    """
    try:
        yield
    except AttributeError, KeyError, OverflowError, TypeError, ValueError:
        raise FastnedConnectionError(
            "Unexpected reply from the Fastned login"
        ) from None


def _text(value: Any) -> str:  # noqa: ANN401 - a value from the server
    """Return the value if it is text."""
    if not isinstance(value, str):
        raise TypeError("Expected text")
    return value


def _name(value: Any) -> str:  # noqa: ANN401 - a value from the server
    """Return the value if it is a plain name, which is safe to show."""
    if not _text(value).isidentifier():
        raise ValueError("Expected a name")
    return value


def _expect_challenge(reply: dict[str, Any], expected: str | None) -> None:
    """Raise an error if the reply does not hold the expected challenge."""
    with _parse_errors():
        name = _name(reply["ChallengeName"])
    if name != expected:
        raise UnsupportedChallenge(
            f"Fastned asks for an unsupported login step: {name}"
        )


def _timestamp(moment: datetime) -> str:
    """Return the time in the format that Cognito needs."""
    return (
        f"{WEEKDAYS[moment.weekday()]} {MONTHS[moment.month - 1]} {moment.day}"
        f" {moment:%H:%M:%S} UTC {moment.year}"
    )


def _hash(data: bytes) -> bytes:
    """Return the SHA-256 hash."""
    return hashlib.sha256(data).digest()


def _pad(number: int) -> bytes:
    """Return the bytes of a number. Add a zero byte if the first bit is set."""
    return number.to_bytes(number.bit_length() // 8 + 1)


def srp_proof(
    *,
    password: str,
    a: int,
    b_public: int,
    salt: int,
    user_id: str,
    secret_block: bytes,
    timestamp: str,
) -> str:
    """Return the proof that the client knows the password.

    The names a, k, u, and x are the names in RFC 5054.
    """
    if b_public % SRP_N == 0:
        raise ValueError("The public value of the server is not safe")
    a_public = pow(SRP_G, a, SRP_N)
    u = int.from_bytes(_hash(_pad(a_public) + _pad(b_public)))
    if u == 0:
        raise ValueError("The public values are not safe")
    k = int.from_bytes(_hash(_pad(SRP_N) + _pad(SRP_G)))
    identity = _hash(f"{AUTH_POOL}{user_id}:{password}".encode())
    x = int.from_bytes(_hash(_pad(salt) + identity))
    shared = pow(b_public - k * pow(SRP_G, x, SRP_N), a + u * x, SRP_N)

    # HKDF with SHA-256. The key is shorter than one hash, so one round is enough.
    seed = hmac.digest(_pad(u), _pad(shared), "sha256")
    key = hmac.digest(seed, b"Caldera Derived Key\x01", "sha256")[:16]
    message = f"{AUTH_POOL}{user_id}".encode() + secret_block + timestamp.encode()
    return base64.b64encode(hmac.digest(key, message, "sha256")).decode()
