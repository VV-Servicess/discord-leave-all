import io
import json
import urllib.error

import pytest

import discord_leaver as dl


def make_guild(guild_id, name, owner=False):
    return {"id": guild_id, "name": name, "owner": owner}


def test_build_plan_classifies_leave_keep_owner():
    guilds = [
        make_guild("1", "My Server"),
        make_guild("2", "Work Stuff"),
        make_guild("3", "Owner Guild", owner=True),
        make_guild("4", "Random Hangout"),
    ]

    plan = dl.build_plan(guilds, ["My Server", "work *"])

    assert [(p.guild["id"], p.action) for p in plan] == [
        ("1", "keep"),
        ("2", "keep"),
        ("3", "owner"),
        ("4", "leave"),
    ]


def test_matches_keep_by_id_exact_and_name_wildcard():
    guild = make_guild("123", "Roblox Traders")

    assert dl.matches_keep(guild, ["123"])
    assert dl.matches_keep(guild, ["roblox*"])
    assert dl.matches_keep(guild, ["ROBLOX TRADERS"])
    assert not dl.matches_keep(guild, ["1234"])
    assert not dl.matches_keep(guild, ["roblox"])


def test_load_keep_patterns_reads_file(tmp_path):
    keep_file = tmp_path / "keep.txt"
    keep_file.write_text("# comment\n\nMy Server\n  123  \n", encoding="utf-8")

    args = dl.parse_args(["--keep", "CLI Server", "--keep-file", str(keep_file)])

    assert dl.load_keep_patterns(args) == ["CLI Server", "My Server", "123"]


def test_resolve_token_strips_bot_prefix(monkeypatch):
    monkeypatch.setenv("DISCORD_TOKEN", "Bot abc.def.ghi")

    assert dl.resolve_token(dl.parse_args([])) == "abc.def.ghi"


class FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_api_request_waits_on_rate_limit(monkeypatch):
    sleeps = []
    responses = [
        urllib.error.HTTPError(
            "https://discord.com/api/v10/x",
            429,
            "Too Many Requests",
            {},
            io.BytesIO(b'{"retry_after": 1.25}'),
        ),
        FakeResponse({"ok": True}),
    ]

    def fake_urlopen(request, timeout=None):
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(dl.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(dl.time, "sleep", sleeps.append)

    assert dl.api_request("GET", "/x", "token") == {"ok": True}
    assert sleeps == [1.25]


def test_api_request_raises_with_message_on_401(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            "https://discord.com/api/v10/x",
            401,
            "Unauthorized",
            {},
            io.BytesIO(b'{"message": "401: Unauthorized", "code": 0}'),
        )

    monkeypatch.setattr(dl.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(dl.DiscordError) as info:
        dl.api_request("GET", "/x", "token")

    assert info.value.status == 401
    assert "Unauthorized" in info.value.message


def test_get_all_guilds_paginates(monkeypatch):
    page_one = [make_guild(str(i), f"Guild {i}") for i in range(200)]
    page_two = [make_guild("200", "Last Guild")]
    paths = []

    def fake_api(method, path, token):
        paths.append(path)
        return page_two if "after=199" in path else page_one

    monkeypatch.setattr(dl, "api_request", fake_api)

    guilds = dl.get_all_guilds("token")

    assert len(guilds) == 201
    assert len(paths) == 2
    assert "after=199" in paths[1]


def test_leave_servers_reports_failures(monkeypatch, capsys):
    calls = []

    def fake_api(method, path, token):
        calls.append((method, path))
        if path.endswith("/bad"):
            raise dl.DiscordError(403, "Missing Access")
        return None

    monkeypatch.setattr(dl, "api_request", fake_api)
    monkeypatch.setattr(dl.time, "sleep", lambda seconds: None)

    plan = [
        dl.PlanItem(make_guild("good", "Good"), "leave"),
        dl.PlanItem(make_guild("bad", "Bad"), "leave"),
    ]

    assert dl.leave_servers(plan, "token", 0) == 1
    assert calls == [
        ("DELETE", "/users/@me/guilds/good"),
        ("DELETE", "/users/@me/guilds/bad"),
    ]

    out = capsys.readouterr().out
    assert "Left 1 of 2 server(s)" in out
    assert "Bad (bad)" in out


def test_leave_servers_ignores_non_targets(monkeypatch):
    monkeypatch.setattr(dl, "api_request", lambda *args: pytest.fail("API should not be called"))

    plan = [
        dl.PlanItem(make_guild("1", "Kept"), "keep"),
        dl.PlanItem(make_guild("2", "Owned", owner=True), "owner"),
    ]

    assert dl.leave_servers(plan, "token", 0) == 0
