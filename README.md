# Fastned for Home Assistant

This integration shows the charging sessions of your Fastned account in Home Assistant. It also shows how much you charged and spent today and this year.

## Important

- This integration is unofficial. It is not connected to Fastned. Fastned does not support it.
- It uses a private interface of the Fastned app. Fastned can change that interface at any time. The integration can then stop working.
- It does not start or stop a charging session. It does not pay for anything.
- The sensors are not yet confirmed with a real charging session. Their values can be wrong or missing.

## Requirements

- Home Assistant 2026.10.0 or newer.
- A Fastned account with a phone number and a password.
- [HACS](https://hacs.xyz/), for the installation steps below.

## Install with HACS

1. Open HACS in Home Assistant.
2. Open the menu with the three dots. Select **Custom repositories**.
3. Enter `https://github.com/RonaldPhilipsen/hass-fastned` as the repository.
4. Select **Integration** as the type. Select **Add**.
5. Search for **Fastned** in HACS. Select **Download**.
6. Restart Home Assistant.

HACS can only install from GitHub, so it uses the GitHub mirror of this project. The project itself is on [git.rphilipsen.nl](https://git.rphilipsen.nl/ronald245/hass-fastned).

## Add your account

1. Go to **Settings** > **Devices & services**.
2. Select **Add integration**. Search for **Fastned**.
3. Enter your phone number with the country code, for example `+31612345678`. Enter your password.
4. If Fastned sends you a text message, enter the code.

The integration supports a sign-in with a password, with or without a code by text message. It does not support other sign-in steps.

If Fastned no longer accepts the login, Home Assistant asks you to sign in again.

## Entities

### Totals

| Entity | Meaning |
|---|---|
| Charged today | Energy of the sessions that started today |
| Charged this year | Energy of the sessions that started this year |
| Spent today | Cost of the sessions that started today, with tax |
| Spent this year | Cost of the sessions that started this year, with tax |

The day and the year follow the time zone of Home Assistant.

Fastned can add the cost of a session later than the session itself. Until then, the cost is not in the totals. The attribute `sessions_without_cost` shows how many sessions still wait for their cost.

The cost is in the currency of your Home Assistant. If you charged in a country with a different currency, the attribute `other_currencies` shows that cost. The total does not include it.

The totals hold the cost of sessions only. They do not hold the monthly fee of a subscription. Fastned can also subtract charging credits later, and the totals do not show that.

### Active session

| Entity | Meaning |
|---|---|
| Charging | On while your car charges |
| Battery | Battery level of your car |
| Charging speed | Power of the session |
| Energy delivered | Energy of the session |
| Session start | Time at which the session started |

If there is no session, **Charging** is off and the sensors are unknown.

## How often it refreshes

- Active session: each 30 seconds. Without a session: each 5 minutes.
- Totals: each hour, and after a session ends.

A new session can therefore show up to 5 minutes late.

## Privacy

- Your password is not stored. It is only used to sign in.
- Home Assistant stores the login tokens of your account. A token is a key that gives access to your account. The tokens can hold personal data, such as your phone number.
- Home Assistant keeps the tokens in its data folder. Your backups also hold them. Keep both safe.
- The integration sends requests only to the Fastned server.
- If you remove the account from Home Assistant, the stored tokens are removed.

## Problems

You can download diagnostics from the menu of the integration entry. They contain no password, tokens, or phone number.

If your log says that Fastned sent a session without a status, or without all expected fields, please [open an issue](https://git.rphilipsen.nl/ronald245/hass-fastned/issues). The message contains field names and no values.

## Development

You need [mise](https://mise.jdx.dev/). It installs `uv` and `prek`.

```sh
mise trust
mise install
```

`mise install` also installs the git hooks.

`mise exec --` runs a command with these tools. It also works if mise is not active in your shell.

Run the tests:

```sh
mise exec -- uv run pytest -n auto
```

Run all hooks on all files:

```sh
mise exec -- prek run --all-files
```

The hooks run on each commit. The tests also run before each push.

The tests use a mocked server. They send no requests to Fastned.

## License

This project uses the MIT license. Read [LICENSE](LICENSE).
