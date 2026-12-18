# discord-leave-all

[![CI](https://github.com/VV-Servicess/discord-leave-all/actions/workflows/ci.yml/badge.svg)](https://github.com/VV-Servicess/discord-leave-all/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Two small Python tools for managing your own Discord account's server list:

- **`discord_leaver.py`** — bulk-leave Discord servers on your account. Only
  acts when you explicitly pass `--leave` and confirm. Dependency-free.
- **`find_token.py`** — finds and decrypts the session token stored by the
  Discord desktop app on Windows (recover the key via DPAPI, decrypt AES-GCM
  tokens from the local LevelDB store, verify which are live). Needs
  `cryptography`.

Both are for **your own account on your own machine**. Never run them with
someone else's token.

## Requirements

- Python 3.10+ (tested on 3.11–3.13)
- Windows (for `find_token.py`; `discord_leaver.py` is cross-platform)
- A Discord **user account token** (not a bot token)
- `pip install cryptography` (only for `find_token.py`)

## Install

Use the scripts directly from a checkout (see Quick start), or install them as
commands:

```powershell
pipx install ".[token]"
discord-leaver --help
discord-find-token --help
```

## Development

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
ruff check .
pytest
```

CI runs lint and tests on Windows and Linux for Python 3.11 and 3.13.


## Quick start

```powershell
# 1. Find your Discord desktop token (Windows)
python find_token.py

# 2. See what your account is in and what the tool would leave (dry run - safe)
$env:DISCORD_TOKEN = "<token from step 1>"
python discord_leaver.py

# 3. Leave everything, but keep a couple of servers
python discord_leaver.py --leave --keep "My Server" --keep "123456789012345678"

# 4. Leave everything with no prompt (be sure!)
python discord_leaver.py --leave --yes
```

Alternatively pass the token with `--token`, or just run the script and it
will prompt for it (hidden input).

## `discord_leaver.py`

| Option | Meaning |
| --- | --- |
| `--leave` | Actually leave servers. Without it, the tool is a dry run. |
| `--keep ID_OR_PATTERN` | Keep a server by exact ID or by name pattern (case-insensitive, `*` and `?` wildcards). Repeatable. |
| `--keep-file FILE` | Read one `--keep` ID/pattern per line. `#` comments and blank lines are ignored. |
| `--delay SECONDS` | Pause between leave requests (default `1.0`, minimum `0.25`). |
| `--yes` | Skip the `Type LEAVE to confirm` prompt. |
| `--token TOKEN` | Pass the token directly. Prefer the env var so it doesn't end up in shell history. |

What it does:

1. Verifies the token and prints which account you're logged in as, so you don't
   wipe the wrong account.
2. Fetches all your servers (paginated, so >200 works too).
3. Classifies each server as **LEAVE**, **keep** (matched `--keep`), or
   **skip** (you own it and can't leave without transferring/deleting).
4. Only after `--leave` + confirmation, sends `DELETE /users/@me/guilds/{id}`
   for each target, waiting `--delay` seconds between requests and respecting
   HTTP 429 rate limits.
5. Prints a summary and any failures, exiting non-zero if something failed.

## `find_token.py`

| Option | Meaning |
| --- | --- |
| `--no-check` | Skip verifying tokens against `/users/@me` (no network). |
| `--json` | Print machine-readable output: candidates plus live tokens. |

How it works:

1. Reads `%APPDATA%\discord\Local State` and DPAPI-decrypts the `os_crypt`
   AES key for the current Windows user (also checks the PTB and Canary
   clients if present).
2. Scans `Local Storage\leveldb` for encrypted token entries and decrypts them.
3. Calls `GET /users/@me` with each candidate so you only see the token that's
   actually live, and which account it belongs to.

### Getting your token manually

If you'd rather not run a script, in the Discord desktop app press
`Ctrl+Shift+I` -> **Application** -> **Local Storage** -> `https://discord.com`
-> the `token` value. Do not paste tokens into random websites or share them.

## Warnings

- **Leaving a server is irreversible.** Roles, memberships, and access are gone.
- **You cannot leave a server you own** via the API; the tool detects and skips
  those. Transfer ownership or delete the server first.
- **Your token is a full-access credential.** Don't commit it, paste it in
  public issues/chats, or share it. This repo contains no tokens.
- **Automating a user account ("self-botting") violates Discord's Terms of
  Service** and can get your account limited or terminated. That's a risk you
  take on yourself.
- Rate limits are enforced by Discord; don't lower `--delay` aggressively.

## Files

- `discord_leaver.py` — bulk-leave tool (stdlib only)
- `find_token.py` — local token recovery/decryption tool (`cryptography` required)
- `README.md` — this file
- `.gitignore` — keeps caches, logs, and local token files out of git
- `tests/` — pytest suite for both tools
- `.github/workflows/ci.yml` — lint + test CI

## License

MIT — see [LICENSE](LICENSE). Not affiliated with or endorsed by Discord Inc.
