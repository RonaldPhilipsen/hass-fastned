# Fastned for Home Assistant

This integration shows the charging sessions of your Fastned account in Home Assistant. It also shows how much you charged and spent today and this year.

## Important

- This integration is unofficial. It is not connected to Fastned. Fastned does not support it.
- It uses a private interface of the Fastned app. Fastned can change that interface at any time. The integration can then stop working.
- It does not start or stop a charging session. It does not pay for anything.
- The sensors of the active session have no value until a charging session starts. Home Assistant shows them as unknown. After the session, they are unknown again.

## Requirements

- Home Assistant 2026.10.0 or newer.
- A Fastned account with a phone number and a password.

<!-- ha-marketplace:exclude-start -->
## Installation

[![Open this repository in the Marketplace of your Home Assistant.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=RonaldPhilipsen&repository=hass-fastned&category=integration)

In Home Assistant 2026.11 or later, use the Marketplace:

1. Select the button above. You can also go to **Settings > Marketplace**, select **Add from link**, and enter `https://github.com/RonaldPhilipsen/hass-fastned`.
2. If Home Assistant asks for a GitHub connection, connect your GitHub account.
3. Install "Fastned". If Home Assistant asks for a restart, restart it.

In Home Assistant 2026.10, use HACS (the community store before the Marketplace). Add the same address as a custom repository of the type **Integration**, download "Fastned", and restart Home Assistant.

The Marketplace and HACS can only install from GitHub, so they use the GitHub mirror of this project. The project itself is on [git.rphilipsen.nl](https://git.rphilipsen.nl/ronald245/hass-fastned).

To install without them, copy the folder `custom_components/fastned` to the `custom_components` folder of your Home Assistant configuration. Then restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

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

If your log says that Fastned sent a session without a status, or without all expected fields, please [open an issue](https://github.com/RonaldPhilipsen/hass-fastned/issues). The message contains field names and no values.

<!-- ha-marketplace:exclude-start -->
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

## Release

The `Release` workflow on Forgejo makes the versions after each merge to `main`. The program semVersie reads the title of the pull request. If the title has no type, it reads the commit messages. `fix:` gives a patch version, `feat:` gives a minor version, and `!` (a breaking change) gives a major version.

The workflow writes the version in `manifest.json`, and commits and tags that change. The manifest on `main` always has the version `0.0.0`. Then the workflow creates the release on Forgejo, with the file `fastned.zip` for the Marketplace.

The push mirror copies the tag to GitHub, but not the release. The workflow copies the release with the secret `GH_RELEASE_TOKEN`. This is a fine-grained GitHub token for the mirror, with read and write access to "Contents".
<!-- ha-marketplace:exclude-end -->

## License

This project uses the MIT license. Read [LICENSE](LICENSE).
