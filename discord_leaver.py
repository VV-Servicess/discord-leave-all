#!/usr/bin/env python3
"""
discord_leaver.py - Bulk-leave Discord servers on your own account.

By default this script only LISTS your servers and shows what it *would* do.
Nothing is left until you pass --leave and confirm.

Usage:
  python discord_leaver.py                              # show what would happen
  python discord_leaver.py --leave                      # leave everything (asks to confirm)
  python discord_leaver.py --leave --keep "My Server"   # leave all except named servers
  python discord_leaver.py --leave --keep "123456789" --keep "Work *" --delay 2
  python discord_leaver.py --leave --yes                # skip the confirmation prompt

The token is read from --token, the DISCORD_TOKEN environment variable, or
prompted for (hidden input). It is a normal user account token, never shared
or written to disk by this script.

IMPORTANT
  * Leaving a server is irreversible. You lose roles, history, and access.
  * You cannot leave a server you OWN; transfer ownership or delete it first.
    Owned servers are detected and skipped automatically.
  * Automating a user account ("self-botting") violates Discord's Terms of
    Service and can get your account actioned. Use at your own risk.
  * The script respects rate limits (HTTP 429) and pauses --delay seconds
    (default 1.0) between requests so you don't hammer the API.
"""

from __future__ import annotations

import argparse
import fnmatch
import getpass
import json
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Optional

API_BASE = "https://discord.com/api/v10"
USER_AGENT = "DiscordLeaveAll/1.1 (personal-use script)"
PAGE_SIZE = 200
MAX_RATE_LIMIT_WAITS = 6
MAX_TRANSIENT_RETRIES = 3


class DiscordError(Exception):
    """An error returned by the Discord API."""

    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message
        super().__init__(f"HTTP {status}: {message}" if status else message)


def _read_json(body: bytes) -> Any:
    if not body:
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None


def api_request(method: str, path: str, token: str) -> Any:
    """Perform a request against the Discord API.

    Handles 429 rate limits (waits and retries) and transient 5xx/network
    errors (exponential backoff). Raises DiscordError on failure.
    """
    url = API_BASE + path
    rate_limit_waits = 0
    transient_failures = 0

    while True:
        request = urllib.request.Request(
            url,
            method=method,
            headers={
                "Authorization": token,
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return _read_json(response.read())
        except urllib.error.HTTPError as exc:
            data = _read_json(exc.read())

            if exc.code == 429:
                rate_limit_waits += 1
                if rate_limit_waits > MAX_RATE_LIMIT_WAITS:
                    raise DiscordError(429, "still rate limited after repeated waits") from None
                retry_after = 1.0
                if isinstance(data, dict):
                    try:
                        retry_after = float(data.get("retry_after", retry_after))
                    except (TypeError, ValueError):
                        pass
                elif exc.headers.get("Retry-After"):
                    try:
                        retry_after = float(exc.headers["Retry-After"])
                    except ValueError:
                        pass
                retry_after = max(0.5, min(retry_after, 60.0))
                print(f"    rate limited; waiting {retry_after:.1f}s ...", flush=True)
                time.sleep(retry_after)
                continue

            if exc.code >= 500 and transient_failures < MAX_TRANSIENT_RETRIES:
                transient_failures += 1
                wait = 2 ** transient_failures
                print(f"    server error {exc.code}; retrying in {wait}s ...", flush=True)
                time.sleep(wait)
                continue

            message = ""
            if isinstance(data, dict):
                message = str(data.get("message", ""))
                code = data.get("code")
                if code is not None:
                    message = f"{message} (code {code})" if message else f"code {code}"
            raise DiscordError(exc.code, message or str(exc.reason)) from None

        except urllib.error.URLError as exc:
            if transient_failures < MAX_TRANSIENT_RETRIES:
                transient_failures += 1
                wait = 2 ** transient_failures
                print(f"    network error ({exc.reason}); retrying in {wait}s ...", flush=True)
                time.sleep(wait)
                continue
            raise DiscordError(0, f"network error: {exc.reason}") from None

        except TimeoutError:
            if transient_failures < MAX_TRANSIENT_RETRIES:
                transient_failures += 1
                wait = 2 ** transient_failures
                print(f"    request timed out; retrying in {wait}s ...", flush=True)
                time.sleep(wait)
                continue
            raise DiscordError(0, "request timed out") from None


def get_me(token: str) -> dict[str, Any]:
    me = api_request("GET", "/users/@me", token)
    if not isinstance(me, dict) or "id" not in me:
        raise DiscordError(0, "unexpected response from /users/@me")
    return me


def get_all_guilds(token: str) -> list[dict[str, Any]]:
    """Return every guild the token's user is a member of (paginated)."""
    guilds: dict[str, dict[str, Any]] = {}
    after: Optional[str] = None

    while True:
        path = f"/users/@me/guilds?limit={PAGE_SIZE}"
        if after:
            path += f"&after={after}"
        page = api_request("GET", path, token)
        if not isinstance(page, list):
            raise DiscordError(0, "unexpected response while listing servers")
        for guild in page:
            if isinstance(guild, dict) and "id" in guild:
                guilds[str(guild["id"])] = guild
        if len(page) < PAGE_SIZE:
            break
        after = str(page[-1]["id"])

    return sorted(guilds.values(), key=lambda g: str(g.get("name", "")).lower())


def matches_keep(guild: dict[str, Any], patterns: list[str]) -> bool:
    """A keep pattern matches a guild ID exactly or its name via shell-style
    wildcards (case-insensitive)."""
    guild_id = str(guild.get("id", ""))
    name = str(guild.get("name", ""))
    for pattern in patterns:
        if pattern == guild_id:
            return True
        if fnmatch.fnmatchcase(name.lower(), pattern.lower()):
            return True
    return False


@dataclass
class PlanItem:
    guild: dict[str, Any]
    action: str  # "leave", "keep", "owner"


def build_plan(guilds: list[dict[str, Any]], keep: list[str]) -> list[PlanItem]:
    plan: list[PlanItem] = []
    for guild in guilds:
        if matches_keep(guild, keep):
            action = "keep"
        elif guild.get("owner"):
            action = "owner"
        else:
            action = "leave"
        plan.append(PlanItem(guild, action))
    return plan


def print_plan(plan: list[PlanItem], verbose: bool = True) -> None:
    if not plan:
        print("You are not a member of any servers.")
        return

    rows = []
    for index, item in enumerate(plan, start=1):
        guild = item.guild
        name = str(guild.get("name", "(unnamed server)"))
        label = {
            "leave": "LEAVE",
            "keep": "keep (--keep)",
            "owner": "skip (you own it)",
        }[item.action]
        rows.append((str(index), name, str(guild.get("id", "")), label))

    index_w = max(len("  #"), max(len(r[0]) for r in rows))
    name_w = max(len("Server"), max(_visible_len(r[1]) for r in rows))
    id_w = max(len("ID"), max(len(r[2]) for r in rows))
    label_w = max(len("Action"), max(len(r[3]) for r in rows))

    print(f"{'#':>{index_w}}  {'Server':<{name_w}}  {'ID':<{id_w}}  {'Action':<{label_w}}")
    print(f"{'-' * index_w}  {'-' * name_w}  {'-' * id_w}  {'-' * label_w}")
    for num, name, guild_id, label in rows:
        print(f"{num:>{index_w}}  {name:<{name_w}}  {guild_id:<{id_w}}  {label:<{label_w}}")

    leave_count = sum(1 for p in plan if p.action == "leave")
    keep_count = sum(1 for p in plan if p.action == "keep")
    owner_count = sum(1 for p in plan if p.action == "owner")
    print()
    print(
        f"{len(plan)} server(s) total: {leave_count} to leave, "
        f"{keep_count} kept, {owner_count} owned (cannot be left automatically)."
    )
    if owner_count:
        print(
            "Servers you own must be transferred to someone else or deleted manually "
            "before they stop appearing here."
        )


def _visible_len(text: str) -> int:
    # Width estimate that is good enough for alignment; avoids crashing on
    # wide/odd unicode in server names.
    return len(text)


def resolve_token(args: argparse.Namespace) -> str:
    token = args.token or os.environ.get("DISCORD_TOKEN")
    if not token:
        if not sys.stdin.isatty():
            raise SystemExit(
                "No token provided. Pass --token, set DISCORD_TOKEN, or run interactively."
            )
        print(
            "Paste your Discord user token (input is hidden).\n"
            "Never share it, and never run code you don't trust with it.",
            file=sys.stderr,
        )
        token = getpass.getpass("Token: ")
    token = token.strip()
    if token.lower().startswith("bot "):
        token = token[4:].strip()
        print(
            "Note: removed the 'Bot ' prefix. This tool only works with a user "
            "account token, not a bot token.",
            file=sys.stderr,
        )
    if not token:
        raise SystemExit("Empty token.")
    return token


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="discord_leaver.py",
        description=(
            "Bulk-leave Discord servers on your own account. "
            "Without --leave this only shows what would happen."
        ),
        epilog=(
            "examples:\n"
            "  python discord_leaver.py\n"
            "  python discord_leaver.py --leave --keep \"My Server\"\n"
            "  python discord_leaver.py --leave --keep 123456789012345678 --delay 2\n"
            "  python discord_leaver.py --leave --yes\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--leave",
        action="store_true",
        help="actually leave the servers (default: dry run, list only)",
    )
    parser.add_argument(
        "--keep",
        action="append",
        default=[],
        metavar="ID_OR_PATTERN",
        help=(
            "do not leave a server: exact server ID or case-insensitive name "
            "pattern (supports * and ?). May be given multiple times."
        ),
    )
    parser.add_argument(
        "--keep-file",
        metavar="FILE",
        help="file with one --keep ID/pattern per line (blank lines and # comments ignored)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        metavar="SECONDS",
        help="pause between leave requests (default: 1.0, minimum: 0.25)",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="with --leave: skip the confirmation prompt",
    )
    parser.add_argument(
        "--token",
        help="Discord user token (prefer the DISCORD_TOKEN environment variable)",
    )
    return parser.parse_args(argv)


def load_keep_patterns(args: argparse.Namespace) -> list[str]:
    patterns = list(args.keep)
    if args.keep_file:
        try:
            with open(args.keep_file, "r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if line and not line.startswith("#"):
                        patterns.append(line)
        except OSError as exc:
            raise SystemExit(f"Could not read --keep-file: {exc}") from None
    return patterns


def confirm(count: int) -> bool:
    try:
        answer = input(
            f"\nType 'LEAVE' to confirm leaving {count} server(s), or press Enter to cancel: "
        )
    except EOFError:
        return False
    return answer.strip().lower() == "leave"


def leave_servers(plan: list[PlanItem], token: str, delay: float) -> int:
    targets = [item for item in plan if item.action == "leave"]
    if not targets:
        print("Nothing to leave.")
        return 0

    left = 0
    failures: list[tuple[str, str, str]] = []
    interrupted = False

    try:
        for position, item in enumerate(targets, start=1):
            guild = item.guild
            name = str(guild.get("name", "(unnamed server)"))
            guild_id = str(guild.get("id", ""))
            print(f"[{position}/{len(targets)}] Leaving {name} ({guild_id}) ... ", end="", flush=True)
            try:
                api_request("DELETE", f"/users/@me/guilds/{guild_id}", token)
                left += 1
                print("done", flush=True)
            except DiscordError as exc:
                failures.append((name, guild_id, str(exc)))
                print(f"FAILED: {exc}", flush=True)

            if position < len(targets):
                time.sleep(delay)
    except KeyboardInterrupt:
        interrupted = True
        print("\nInterrupted; stopping.", flush=True)

    print()
    print("=" * 60)
    print(
        f"Left {left} of {len(targets)} server(s)."
        + (f" {len(failures)} failed." if failures else "")
        + (f" {len(targets) - left - len(failures)} not attempted." if interrupted else "")
    )
    if failures:
        print("\nFailures:")
        for name, guild_id, reason in failures:
            print(f"  - {name} ({guild_id}): {reason}")
        if any("owner" in reason.lower() for _, _, reason in failures):
            print("\nServers you own cannot be left; transfer ownership or delete them.")

    if interrupted:
        return 130
    return 0 if not failures else 1


def main(argv: Optional[list[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass

    args = parse_args(argv)
    keep_patterns = load_keep_patterns(args)
    delay = max(0.25, args.delay)
    token = resolve_token(args)

    print("Checking token and fetching your servers ...", flush=True)
    try:
        me = get_me(token)
        guilds = get_all_guilds(token)
    except DiscordError as exc:
        if exc.status == 401:
            print(
                "Discord rejected the token (401 Unauthorized). Check that it is "
                "current, complete, and not a bot token.",
                file=sys.stderr,
            )
        else:
            print(f"Could not fetch your servers: {exc}", file=sys.stderr)
        return 2

    username = str(me.get("username", "unknown"))
    print(f"Logged in as {username} (id {me.get('id')}).\n")

    plan = build_plan(guilds, keep_patterns)
    print_plan(plan)

    if not args.leave:
        print("\nDry run only - nothing was left. Re-run with --leave to actually leave.")
        return 0

    targets = [item for item in plan if item.action == "leave"]
    if not targets:
        print("\nNothing to leave.")
        return 0

    if not args.yes and not confirm(len(targets)):
        print("Cancelled - no servers were left.")
        return 0

    print()
    return leave_servers(plan, token, delay)


if __name__ == "__main__":
    sys.exit(main())
