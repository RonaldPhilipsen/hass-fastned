"""Config flow of the Fastned integration."""

import re
from typing import TYPE_CHECKING, Any

import probatio
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import FastnedAuthError, FastnedConnectionError
from .auth import (
    FastnedAuth,
    InvalidCode,
    InvalidCredentials,
    SmsChallenge,
    Tokens,
    UnsupportedChallenge,
    read_user_id,
)
from .const import DOMAIN

if TYPE_CHECKING:
    from collections.abc import Mapping

PHONE_FORMAT = re.compile(r"\+[1-9][0-9]{7,14}")
CODE_FORMAT = re.compile(r"[0-9]+")

SIGN_IN_SCHEMA = probatio.Schema(
    {
        probatio.Required("phone"): TextSelector(
            TextSelectorConfig(type=TextSelectorType.TEL, autocomplete="tel")
        ),
        probatio.Required("password"): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD, autocomplete="current-password"
            )
        ),
    }
)
SMS_SCHEMA = probatio.Schema(
    {
        probatio.Required("code"): TextSelector(
            TextSelectorConfig(autocomplete="one-time-code")
        )
    }
)


class FastnedConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a Fastned account."""

    VERSION = 1

    def __init__(self) -> None:
        """Start without a login."""
        # The phone number as the user typed it, to show it again after an error.
        self._phone = ""
        self._challenge: SmsChallenge | None = None

    @property
    def _auth(self) -> FastnedAuth:
        """Return a login client without tokens."""
        return FastnedAuth(async_get_clientsession(self.hass))

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in to add an account."""
        return await self._sign_in(user_input)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start a new sign-in, because the server rejected the stored login."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in again to an account that is already added."""
        return await self._sign_in(user_input)

    async def _sign_in(self, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        """Start a login with the phone number and the password.

        The password stays in this call. The flow does not keep it.
        """
        if user_input is None:
            return self._show_sign_in({})
        self._phone = user_input["phone"]
        phone = "".join(self._phone.split())
        if not PHONE_FORMAT.fullmatch(phone):
            return self._show_sign_in({"phone": "invalid_phone"})
        try:
            result = await self._auth.sign_in(phone, user_input["password"])
            if isinstance(result, SmsChallenge):
                self._challenge = result
                return await self.async_step_sms()
            user_id = read_user_id(result.id_token)
        except InvalidCredentials:
            return self._show_sign_in({"base": "invalid_auth"})
        except FastnedConnectionError:
            return self._show_sign_in({"base": "cannot_connect"})
        except FastnedAuthError:
            return self._show_sign_in({"base": "unsupported_login"})
        return await self._finish(user_id, result)

    def _show_sign_in(self, errors: dict[str, str]) -> ConfigFlowResult:
        """Show the form for the phone number and the password."""
        reauth = self.source == SOURCE_REAUTH
        return self.async_show_form(
            step_id="reauth_confirm" if reauth else "user",
            data_schema=self.add_suggested_values_to_schema(
                SIGN_IN_SCHEMA, {"phone": self._phone}
            ),
            errors=errors,
        )

    async def async_step_sms(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Finish a login with the code from the text message."""
        errors: dict[str, str] = {}
        if user_input is not None and self._challenge is not None:
            code = "".join(user_input["code"].split())
            try:
                if not CODE_FORMAT.fullmatch(code):
                    raise InvalidCode("The code is not a number")
                tokens = await self._auth.confirm_sms(self._challenge, code)
                user_id = read_user_id(tokens.id_token)
            except InvalidCode:
                errors["code"] = "invalid_code"
            except FastnedConnectionError:
                errors["base"] = "cannot_connect"
            except UnsupportedChallenge:
                return self._show_sign_in({"base": "unsupported_login"})
            except FastnedAuthError:
                # The server no longer accepts this login, so start a new one.
                return self._show_sign_in({"base": "code_expired"})
            else:
                return await self._finish(user_id, tokens)
        return self.async_show_form(
            step_id="sms", data_schema=SMS_SCHEMA, errors=errors
        )

    async def _finish(self, user_id: str, tokens: Tokens) -> ConfigFlowResult:
        """Add the account, or store the new tokens of an account."""
        await self.async_set_unique_id(f"account_{user_id}", raise_on_progress=False)
        if self.source == SOURCE_REAUTH:
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data_updates={"tokens": tokens.as_dict()}
            )
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title="Fastned account",
            data={"tokens": tokens.as_dict()},
        )
