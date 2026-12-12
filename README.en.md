# povo2.0 promo automation

[简体中文](README.md) | [繁體中文](README.zh-Hant.md) | [日本語](README.ja.md) | English

A self-hosted scheduler for povo2.0 promo codes. It supports two-stage email OTP login and encrypted scheduling via GitHub Actions, as well as a persistent Docker service with a LAN web dashboard.

> [!NOTE]
> Unofficial, self-hosted tool built on undocumented povo2.0 mobile APIs and not affiliated with povo2.0/KDDI. Endpoints may change with app updates; use at your own discretion. Keep live account state (`state/session.enc`) and Secrets in your own separate private repository.

## Features

- **Two-stage email OTP login**: initialize sessions directly in GitHub Actions without running an Android VM
- **Encrypted state bundle**: sessions, device metadata, promo code, and schedule are encrypted at rest with AES-256-GCM (scrypt KDF); plaintext exists only inside the ephemeral runner
- **Single-submit safeguard**: refreshes short-lived tokens automatically and submits at most once after due time; unconfirmed outcomes enter `unknown` and halt retries
- **Allowlisted logging**: omits tokens, device IDs, user IDs, and promo codes from logs
- **Flexible deployment**: run on GitHub Actions or self-host with Docker Worker + LAN WebUI (bound to `127.0.0.1` by default)
- **Automated checks**: CI runs `ruff`, `mypy --strict`, unit tests, Compose validation, and Docker image builds

## GitHub Actions quick start

Prepare your povo2.0 login email, the latest 6-digit email OTP, and a reusable promo code, then configure Repository Secrets in two steps:

1. Create a repo from this template or fork it (**Private** recommended).
2. Enable **Read and write permissions** under **Settings → Actions → General → Workflow permissions**.
3. Add two Secrets under **Settings → Secrets and variables → Actions**:
   - `POVO_BUNDLE_KEY`: random passphrase of at least 20 characters (keep permanently)
   - `POVO_LOGIN_EMAIL`: your povo2.0 login email
4. Run **Start povo2.0 email login** and wait for the OTP email.
5. Add:
   - `POVO_LOGIN_OTP`: the latest 6-digit code from the email
   - `POVO_PROMO_CODE`: your promo code
6. Within 15 minutes, run **Finish povo2.0 login and redeem once**. Upon confirmed success, the next run is automatically scheduled for 7 days and 1 minute later.
7. Once `state/session.enc` is committed, delete `POVO_LOGIN_EMAIL`, `POVO_LOGIN_OTP`, and `POVO_PROMO_CODE`, keeping only `POVO_BUNDLE_KEY`.

After setup, **povo2.0 session keeper** checks hourly and only refreshes/waits when the target minute is within 65 minutes, skipping all other runs. See the [GitHub Actions guide](docs/GITHUB_ACTIONS.en.md) for full details and Android session import.

## Docker self-hosting

For persistent operation with the LAN dashboard on your own server or NAS:

```bash
cp .env.example .env
python3 tools/init_data.py --data-dir ./data
cp /path/to/credentials.xml ./data/credentials.xml
cp /path/to/device.xml ./data/device.xml
chmod 600 ./data/*
docker compose up -d --build
```

Open `http://127.0.0.1:17820/` to verify authentication, then enable redemption in `.env`:

```dotenv
POVO_ENABLE_REDEMPTION=1
```

## Notes & known limitations

- Login/profile endpoints do not expose a reliable promo expiration timestamp (JWT `exp` is only the short-lived session token), so scheduling counts 7 days and 1 minute from each confirmed redemption.
- Accounts with multiple concurrent add-ons may return `MULTIPLE_ADDONS_FOUND` (currently unhandled).
- GitHub Actions cron schedules can be delayed; use Docker self-hosting for reliable timing and persistent session refresh.
- Never commit `.env`, `data/`, `*.xml`, decrypted state, or promo codes to Git. See [SECURITY.md](SECURITY.md) for security details.

## Development & testing

```bash
ruff format --check .
ruff check .
mypy
python3 -m unittest discover -s tests -v
docker compose config
docker compose build
```

## Contributors

See [CONTRIBUTORS.md](CONTRIBUTORS.md). Maintained by [@azarashi11037](https://github.com/azarashi11037), with AI-assisted development from [@codex](https://github.com/codex) and **Google Antigravity (AGY)**.

## License

[MIT License](LICENSE)
