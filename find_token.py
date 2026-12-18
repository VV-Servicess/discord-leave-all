"""Locate and decrypt the Discord desktop app token for the current Windows user.

The Discord desktop client stores its session token in a LevelDB database under
%APPDATA%\\discord\\Local Storage\\leveldb. Modern versions encrypt the token
with AES-256-GCM using a key that is itself protected by Windows DPAPI (the
"os_crypt.encrypted_key" entry in Local State). This script recovers that key
for the current user and decrypts every token it finds, then optionally checks
each one against the Discord API so you know which are still live.

Requirements:
    pip install cryptography

Usage:
    python find_token.py                # decrypt, verify, print live token(s)
    python find_token.py --no-check     # skip the /users/@me verification
    python find_token.py --json         # machine-readable output

Notes:
    * Only works on Windows, for the currently logged-in Windows user, and
      only for tokens still stored in the local app's encrypted store.
    * Your token is a full-access credential for your Discord account. Never
      commit it, paste it in public, or share it with anyone.
"""

from __future__ import annotations

import argparse
import base64
import glob
import json
import os
import re
import sys
import urllib.error
import urllib.request
from typing import Optional

try:
    import ctypes
    import ctypes.wintypes as wt
except (ImportError, ValueError):  # pragma: no cover - non-Windows platforms
    ctypes = None  # type: ignore[assignment]
    wt = None  # type: ignore[assignment]

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:  # pragma: no cover
    sys.exit("Missing dependency: run 'pip install cryptography' first.")

VARIANTS = ("discord", "discordptb", "discordcanary")
ENC_RE = re.compile(rb"dQw4w9WgXcQ:[A-Za-z0-9+/]{20,}={0,2}")
LEGACY_RE = re.compile(rb"(?:mfa\.[\w-]{84}|[\w-]{24,}\.[\w-]{6}\.[\w-]{27,})")


if wt is not None:

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def dpapi_unprotect(data: bytes) -> bytes:
    """Decrypt a DPAPI blob for the current Windows user."""
    if ctypes is None or wt is None:
        raise OSError("DPAPI is only available on Windows")
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    )
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def get_aes_key(app_dir: str) -> bytes:
    """Recover the 32-byte AES key from a Discord console's Local State file."""
    state_path = os.path.join(app_dir, "Local State")
    with open(state_path, encoding="utf-8") as handle:
        state = json.load(handle)
    encrypted_key = state.get("os_crypt", {}).get("encrypted_key")
    if not encrypted_key:
        raise ValueError("no os_crypt.encrypted_key in Local State")
    raw = base64.b64decode(encrypted_key)
    if raw[:5] != b"DPAPI":
        raise ValueError("unexpected key format (expected DPAPI-prefixed key)")
    return dpapi_unprotect(raw[5:])


def check_token(token: str) -> tuple[bool, str]:
    """Ask Discord who this token belongs to. Returns (is_valid, description)."""
    request = urllib.request.Request(
        "https://discord.com/api/v10/users/@me",
        headers={"Authorization": token, "User-Agent": "discord-find-token/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            data = json.loads(response.read())
            return True, f"{data.get('username')} (id {data.get('id')})"
    except urllib.error.HTTPError as exc:
        return False, f"rejected (HTTP {exc.code})"
    except Exception as exc:  # noqa: BLE001 - network errors are just "unverified"
        return False, f"could not verify ({type(exc).__name__})"


def collect_from_dir(ldb_dir: str, key: bytes) -> list[dict]:
    """Decrypt all token candidates found in a leveldb directory."""
    found: list[dict] = []
    for path in sorted(glob.glob(os.path.join(ldb_dir, "*"))):
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError:
            continue  # e.g. LOCK file held by the running app
        source = os.path.basename(path)

        seen: set[bytes] = set()
        for match in ENC_RE.findall(data):
            if match in seen:
                continue
            seen.add(match)
            try:
                blob = base64.b64decode(match[len(b"dQw4w9WgXcQ:"):])
                if blob[:3] == b"v10":  # Chromium OSCrypt version prefix
                    blob = blob[3:]
                nonce, ciphertext = blob[:12], blob[12:]
                token = AESGCM(key).decrypt(nonce, ciphertext, None).decode("utf-8")
                found.append({"source": source, "kind": "decrypted", "token": token})
            except Exception:  # noqa: BLE001 - wrong key / malformed entry
                found.append({"source": source, "kind": "decrypt-failed", "token": None})

        for match in dict.fromkeys(LEGACY_RE.findall(data)):
            found.append(
                {"source": source, "kind": "plaintext", "token": match.decode("latin1")}
            )

    return found


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Find and decrypt the Discord desktop token for this Windows user."
    )
    parser.add_argument(
        "--no-check",
        action="store_true",
        help="do not verify tokens against the Discord API",
    )
    parser.add_argument("--json", action="store_true", help="output JSON")
    args = parser.parse_args(argv)

    if os.name != "nt":
        print("This script only works on Windows.", file=sys.stderr)
        return 2

    appdata = os.environ.get("APPDATA", "")
    all_found: list[dict] = []
    saw_app = False

    for variant in VARIANTS:
        app_dir = os.path.join(appdata, variant)
        state_path = os.path.join(app_dir, "Local State")
        ldb_dir = os.path.join(app_dir, "Local Storage", "leveldb")
        if not os.path.isfile(state_path) or not os.path.isdir(ldb_dir):
            continue
        saw_app = True
        try:
            key = get_aes_key(app_dir)
        except Exception as exc:  # noqa: BLE001
            print(f"{variant}: could not recover key: {exc}", file=sys.stderr)
            continue
        for entry in collect_from_dir(ldb_dir, key):
            entry["variant"] = variant
            all_found.append(entry)

    if not saw_app:
        print("No Discord desktop installation found in %APPDATA%.", file=sys.stderr)
        return 1

    tried: dict[str, tuple[bool, str]] = {}
    for entry in all_found:
        token = entry.get("token")
        if not token:
            continue
        if args.no_check:
            entry["valid"], entry["account"] = None, None
            continue
        if token not in tried:
            tried[token] = check_token(token)
        entry["valid"], entry["account"] = tried[token]

    valid_tokens = list(
        dict.fromkeys(
            e["token"] for e in all_found if e.get("token") and e.get("valid") is not False
        )
    )

    if args.json:
        print(json.dumps({"candidates": all_found, "tokens": valid_tokens}, indent=2))
        return 0

    print("Candidates found in local storage:")
    for entry in all_found:
        token = entry.get("token")
        short = f"{token[:12]}...{token[-6:]}" if token and len(token) > 24 else (token or "-")
        status = {True: "VALID", False: "invalid", None: "unverified"}[entry.get("valid")]
        extra = f" - {entry['account']}" if entry.get("account") else ""
        print(
            f"  [{status:<10}] {entry['kind']:<14} {entry['variant']}/{entry['source']}  {short}{extra}"
        )

    if valid_tokens:
        print("\nLive token(s):")
        for token in valid_tokens:
            print(f"\n{token}")
    else:
        print("\nNo live token found. Try re-logging in to the Discord desktop app.")
    return 0 if valid_tokens else 1


if __name__ == "__main__":
    sys.exit(main())
