import base64
import io
import json
import os
import urllib.error

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import find_token as ft


def encrypt_token(key, token):
    """Build a leveldb-style encrypted token entry the way Discord stores it."""
    nonce = os.urandom(12)
    ciphertext = AESGCM(key).encrypt(nonce, token.encode(), None)
    return b"dQw4w9WgXcQ:" + base64.b64encode(b"v10" + nonce + ciphertext)


def test_collect_from_dir_decrypts_v10_tokens(tmp_path):
    key = os.urandom(32)
    entry = encrypt_token(key, "MTAx.abc.def")
    (tmp_path / "000001.ldb").write_bytes(b"prefix" + entry + b"suffix")

    found = ft.collect_from_dir(str(tmp_path), key)

    assert [item["kind"] for item in found] == ["decrypted"]
    assert found[0]["token"] == "MTAx.abc.def"


def test_collect_from_dir_reports_wrong_key(tmp_path):
    (tmp_path / "000001.ldb").write_bytes(encrypt_token(os.urandom(32), "secret"))

    found = ft.collect_from_dir(str(tmp_path), os.urandom(32))

    assert found
    assert all(item["kind"] == "decrypt-failed" for item in found)
    assert all(item["token"] is None for item in found)


def test_collect_from_dir_finds_legacy_plaintext(tmp_path):
    legacy = "mfa." + "a" * 84
    (tmp_path / "000001.ldb").write_bytes(legacy.encode())

    found = ft.collect_from_dir(str(tmp_path), os.urandom(32))

    assert [item["token"] for item in found] == [legacy]


def test_check_token_reports_account(monkeypatch):
    payload = json.dumps({"id": "42", "username": "tester"}).encode()

    class FakeResponse:
        def read(self):
            return payload

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(
        ft.urllib.request, "urlopen", lambda request, timeout=None: FakeResponse()
    )

    assert ft.check_token("token") == (True, "tester (id 42)")


def test_check_token_handles_rejection(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            "https://discord.com/api/v10/users/@me",
            401,
            "Unauthorized",
            {},
            io.BytesIO(b"{}"),
        )

    monkeypatch.setattr(ft.urllib.request, "urlopen", fake_urlopen)

    ok, message = ft.check_token("bad")

    assert not ok
    assert "401" in message
