"""ModUpdater: a mod is replaced only by a release that was downloaded, checked and unpacked, and any
failure leaves the installed version in place."""
from __future__ import annotations

import asyncio
import hashlib
import io
import os
import zipfile

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from core import Status, utils
from extensions.modupdater.extension import ModUpdater
from extensions.modupdater.updater import ModError, ModSpec, ModStore, parse_version, select_release

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)


def _spec(name="AH-6L", **config) -> ModSpec:
    return ModSpec.from_config(name, {"repo": "NettoZer0/AH-6L"} | config)


def _zip(version="0.4.0", prefix="AH-6L/", extra: dict | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zfile:
        zfile.writestr(prefix + "entry.lua", f'declare_plugin("x", {{\n  version = "{version}-ah6l",\n}})')
        zfile.writestr(prefix + "Liveries/a/description.lua", "livery " + version)
        for name, text in (extra or {}).items():
            zfile.writestr(name, text)
    return buffer.getvalue()


def _release(tag="ah-6l-v.0.4.0", data=b"", published=NOW, **extra) -> dict:
    return {"tag_name": tag, "published_at": published.isoformat().replace("+00:00", "Z"), "assets": [
        {"name": "AH-6L.zip", "size": len(data), "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
         "browser_download_url": "https://example.invalid/" + tag, "url": "https://api.invalid/" + tag},
        {"name": "AH-6L.zip.sha256", "size": 1, "browser_download_url": "https://example.invalid/sum"}]} | extra


def _stage(store: ModStore, spec: ModSpec, tmp_path, data: bytes, tag="v0.4.0") -> None:
    archive = tmp_path / "a.zip"
    archive.write_bytes(data)
    release = select_release(spec, [_release(tag, data)], NOW)
    store.stage(spec, release, archive)


def _install_by_hand(home, version="0.2.0", name="AH-6L"):
    folder = home / "Mods" / "aircraft" / name
    folder.mkdir(parents=True)
    (folder / "entry.lua").write_text(f'version = "{version}",')
    (folder / "old.txt").write_text("old")
    return folder


# --- versions and configuration ---------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("ah-6l-v.0.4.0", (0, 4, 0)), ("v1.39", (1, 39)), ("F-111F 1.39", (1, 39)), ("0.4.0-ah6l", (0, 4, 0)),
    ("nightly", None), (None, None), (1.39, (1, 39))])
def test_parse_version(text, expected):
    assert parse_version(text) == expected


@pytest.mark.parametrize("path", ["../x", "Mods/aircraft", "Mods/aircraft/..", "C:/Mods/x", "Config/serverSettings.lua",
                                  "Mods/aircraft/a/b", "Scripts/Hooks/../x", "Missions/x/y"])
def test_a_mod_cannot_own_anything_else(path):
    with pytest.raises(ModError):
        _spec(paths=[path])


@pytest.mark.parametrize("config", [{"repo": "nope"}, {"asset": "("}, {"version": "newest"}])
def test_bad_configuration_is_refused(config):
    with pytest.raises(ModError):
        _spec(**config)


# --- choosing a release -----------------------------------------------------------------------------

def test_highest_version_wins_not_the_newest_or_a_prerelease():
    releases = [_release("v0.3.9"), _release("v0.10.0"), _release("v0.9.0"),
                _release("v1.0.0", prerelease=True), _release("v2.0.0", draft=True)]
    assert select_release(_spec(), releases, NOW).version == (0, 10, 0)


def test_delay_falls_back_to_the_older_release():
    releases = [_release("v0.4.0", published=NOW - timedelta(hours=47)),
                _release("v0.3.0", published=NOW - timedelta(days=9))]
    assert select_release(_spec(delay_hours=48), releases, NOW).version == (0, 3, 0)
    assert select_release(_spec(delay_hours=48), releases, NOW + timedelta(hours=1)).version == (0, 4, 0)


def test_pin():
    releases = [_release("v0.4.0"), _release("v0.3.0")]
    assert select_release(_spec(version="0.3"), releases, NOW).version == (0, 3, 0)
    with pytest.raises(ModError):
        select_release(_spec(version="0.1.0"), releases, NOW)


def test_ambiguous_asset_is_refused():
    with pytest.raises(ModError, match="2 files"):
        select_release(_spec(asset="AH-6L"), [_release()], NOW)


# --- staging ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("prefix", ["AH-6L/", "Mods/aircraft/AH-6L/", "Saved Games/Mods/aircraft/AH-6L/",
                                    "wrapper/AH-6L/"])
def test_every_layout_ends_up_in_the_same_place(tmp_path, prefix):
    store, spec = ModStore(tmp_path / "home"), _spec()
    _stage(store, spec, tmp_path, _zip(prefix=prefix, extra={"README.md": "x"}))
    assert not (tmp_path / "home" / "Mods").exists()
    store.apply(spec)
    folder = tmp_path / "home" / "Mods" / "aircraft" / "AH-6L"
    assert (folder / "Liveries" / "a" / "description.lua").read_text() == "livery 0.4.0"
    assert sorted(os.listdir(tmp_path / "home")) == ["ModUpdater", "Mods"]


def test_damaged_zip(tmp_path):
    store, spec = ModStore(tmp_path / "home"), _spec()
    good = _zip()
    flipped = good.replace(b"livery 0.4.0", b"livery 9.4.0")
    for data in (good[:-40], flipped, b"not a zip"):
        with pytest.raises(ModError, match="damaged"):
            _stage(store, spec, tmp_path, data)
        assert store.staged(spec) is None


@pytest.mark.parametrize("name", ["../evil.lua", "/evil.lua", "C:/evil.lua", "AH-6L/../../evil.lua"])
def test_unsafe_paths(tmp_path, name):
    store, spec = ModStore(tmp_path / "home"), _spec()
    with pytest.raises(ModError, match="unsafe"):
        _stage(store, spec, tmp_path, _zip(extra={name: "x"}))


def test_wrong_version_or_missing_part(tmp_path):
    store = ModStore(tmp_path / "home")
    with pytest.raises(ModError, match="contains version 0.3.0"):
        _stage(store, _spec(), tmp_path, _zip("0.3.0"))
    with pytest.raises(ModError, match="doesn't contain"):
        _stage(store, _spec(paths=["Mods/aircraft/AH-6L", "Scripts/Hooks/x.lua"]), tmp_path, _zip())


# --- swapping ---------------------------------------------------------------------------------------

def test_update_replaces_a_mod_copied_in_by_hand_and_keeps_it(tmp_path):
    home = tmp_path / "home"
    folder = _install_by_hand(home)
    store, spec = ModStore(home), _spec()
    _stage(store, spec, tmp_path, _zip())
    assert (folder / "old.txt").exists()
    assert store.apply(spec) == ((0, 2, 0), (0, 4, 0))
    assert not (folder / "old.txt").exists()
    assert (home / "ModUpdater" / "previous" / "AH-6L" / "files" / "Mods" / "aircraft" / "AH-6L" / "old.txt").exists()
    assert store.staged(spec) is None


def test_failed_swap_restores_every_path(tmp_path, monkeypatch):
    home = tmp_path / "home"
    folder = _install_by_hand(home)
    hook = home / "Scripts" / "Hooks" / "x.lua"
    hook.parent.mkdir(parents=True)
    hook.write_text("old hook")
    store = ModStore(home)
    spec = _spec(paths=["Mods/aircraft/AH-6L", "Scripts/Hooks/x.lua"])
    _stage(store, spec, tmp_path, _zip(extra={"Scripts/Hooks/x.lua": "new hook"}))
    real = os.rename

    def locked(source, target):
        if "staged" in str(source) and str(source).endswith("x.lua"):
            raise PermissionError("in use")
        real(source, target)

    monkeypatch.setattr(os, "rename", locked)
    with pytest.raises(ModError, match="kept 0.2.0"):
        store.apply(spec)
    assert (folder / "old.txt").exists() and hook.read_text() == "old hook"
    assert not store.journal_file.exists()


def test_swap_cut_off_by_a_power_loss_is_undone(tmp_path, monkeypatch):
    home = tmp_path / "home"
    folder = _install_by_hand(home)
    store, spec = ModStore(home), _spec()
    _stage(store, spec, tmp_path, _zip())

    class PowerLoss(BaseException):
        pass

    real = os.rename

    def cut(source, target):
        if "staged" in str(source):
            raise PowerLoss()
        real(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, "rename", cut)
        with pytest.raises(PowerLoss):
            store.apply(spec)
    assert not folder.exists()
    with pytest.raises(ModError, match="cut off"):
        store.apply(spec)
    assert ModStore(home).recover() == ["AH-6L"]
    assert (folder / "old.txt").exists()


def test_no_downgrade_without_a_pin(tmp_path):
    home = tmp_path / "home"
    _install_by_hand(home, "0.5.0")
    old = select_release(_spec(), [_release("v0.4.0")], NOW)
    assert not ModStore(home).needs(_spec(), old)
    assert ModStore(home).needs(_spec(version="0.4.0"), old)


def test_same_version_copied_in_by_hand_is_left_alone(tmp_path):
    home = tmp_path / "home"
    _install_by_hand(home, "0.4.0")
    assert not ModStore(home).needs(_spec(), select_release(_spec(), [_release("v0.4.0")], NOW))


@pytest.mark.parametrize("entry, expected", [
    ('shortName="A-1H",version="0.200.1",state="installed",', (0, 200, 1)),
    ('\tversion\t\t = "2.260207",', (2, 260207)),
    ('-- version = "9.9.9"\nname = "x", -- version = "8.8.8"\nversion = "1.2.3"', (1, 2, 3)),
    ('min_version = "9.9.9", dcs.version = "8.8.8"', None),
])
def test_version_in_entry_lua(tmp_path, entry, expected):
    folder = _install_by_hand(tmp_path / "home")
    (folder / "entry.lua").write_text(entry)
    assert ModStore(tmp_path / "home").installed(_spec()) == expected


# --- the extension ----------------------------------------------------------------------------------

class _Bot:
    def __init__(self):
        self.messages = []

    async def alert(self, title, message, **_):
        self.messages.append(("alert", message))

    async def audit(self, message, **_):
        self.messages.append(("audit", message))


class _World:
    """One server, and a GitHub that answers from a list."""

    def __init__(self, tmp_path, monkeypatch, mods):
        self.releases, self.files, self.downloads, self.bot = [], {}, 0, _Bot()
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.dcs_running = False

        async def is_running():
            raise AssertionError("takes the lock prepare_extensions() already holds: the start would hang")

        self.server = SimpleNamespace(name="Test", status=Status.LOADING, is_running=is_running,
                                      instance=SimpleNamespace(home=str(self.home), name="Test"))
        monkeypatch.setattr("core.utils.find_process", lambda *_: iter([object()] if self.dcs_running else []))
        ext = object.__new__(ModUpdater)
        monkeypatch.setattr(ModUpdater, "bot", self.bot)
        monkeypatch.setattr(ModUpdater, "_download_lock", asyncio.Lock())
        ext.server, ext.node = self.server, SimpleNamespace(proxy=None, proxy_auth=None)
        ext.config = {"cache": str(tmp_path / "cache"), "mods": mods}
        ext._name, ext.log = "ModUpdater", _log()
        ext.store, ext._mods_lock, ext._reported = ModStore(self.home), asyncio.Lock(), {}
        self.ext = ext
        world = self

        async def releases(_self, _session, _spec):
            return world.releases

        class Response:
            def __init__(self, data):
                self.content = self
                self.data = data

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            async def iter_chunked(self, size):
                for i in range(0, len(self.data), 100):
                    yield self.data[i:i + 100]

        class Session:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            def get(self, url, **_):
                world.downloads += 1
                return Response(world.files[url])

        monkeypatch.setattr(ModUpdater, "_releases", releases)
        monkeypatch.setattr(ModUpdater, "_session", lambda _self: Session())

    def publish(self, version, data=None, damaged=False):
        data = data or _zip(version)
        release = _release("v" + version, data)
        self.releases.append(release)
        self.files[release["assets"][0]["browser_download_url"]] = data[:-1] + b"?" if damaged else data

    def version(self):
        return self.ext.store.installed(_spec())


def _log():
    import logging
    return logging.getLogger("test")


MODS = {"AH-6L": {"repo": "NettoZer0/AH-6L"}}


def test_check_only_prepares_and_the_next_start_installs(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch, MODS)
    _install_by_hand(world.home)
    world.publish("0.4.0")

    async def run():
        await world.ext.check()
        await world.ext.check()
        assert world.version() == (0, 2, 0) and world.downloads == 1
        await world.ext.prepare()

    asyncio.run(run())
    assert world.version() == (0, 4, 0)
    assert [x[0] for x in world.bot.messages] == ["audit", "audit"]


@pytest.mark.parametrize("status, running", [(Status.RUNNING, True), (Status.PAUSED, True), (Status.STOPPED, True),
                                             (Status.UNREGISTERED, True), (Status.LOADING, True)])
def test_nothing_is_swapped_while_dcs_runs(tmp_path, monkeypatch, status, running):
    world = _World(tmp_path, monkeypatch, MODS)
    _install_by_hand(world.home)
    world.publish("0.4.0")
    world.server.status, world.dcs_running = status, running

    async def run():
        await world.ext.check()
        await world.ext.prepare()

    asyncio.run(run())
    assert world.version() == (0, 2, 0)


def test_damaged_download_is_reported_once_and_doesnt_stop_the_start(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch, MODS)
    _install_by_hand(world.home)
    world.publish("0.4.0", damaged=True)

    async def run():
        await world.ext.check()
        await world.ext.check()
        assert await world.ext.prepare()

    asyncio.run(run())
    assert world.version() == (0, 2, 0)
    assert [x[0] for x in world.bot.messages] == ["alert"]
    assert not [x for x in (tmp_path / "cache").rglob("*") if x.is_file()]


def test_rollback_with_a_pin(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch, {"AH-6L": {"repo": "NettoZer0/AH-6L"}})

    async def run():
        for version in ("0.3.0", "0.4.0"):
            world.publish(version)
            await world.ext.check()
            await world.ext.prepare()
        assert world.version() == (0, 4, 0)
        world.ext.config["mods"]["AH-6L"]["version"] = "0.3.0"
        await world.ext.check()
        await world.ext.prepare()

    asyncio.run(run())
    assert world.version() == (0, 3, 0)
    assert world.downloads == 2, "the older zip is still cached"


def test_pin_stops_an_update_that_is_already_waiting(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch, {"AH-6L": {"repo": "NettoZer0/AH-6L"}})
    _install_by_hand(world.home, "0.3.0")
    world.publish("0.4.0")

    async def run():
        await world.ext.check()
        world.ext.config["mods"]["AH-6L"]["version"] = "0.3.0"
        await world.ext.prepare()

    asyncio.run(run())
    assert world.version() == (0, 3, 0)


def test_a_real_server_start_doesnt_hang(tmp_path, monkeypatch):
    """Through the real ``prepare_extensions``, with the server's own lock."""
    from core.data.impl.serverimpl import ServerImpl
    world = _World(tmp_path, monkeypatch, MODS)
    _install_by_hand(world.home)
    world.publish("0.4.0")

    async def run():
        await world.ext.check()
        server = object.__new__(ServerImpl)
        server._lock, server.extensions, server.log = asyncio.Lock(), {"ModUpdater": world.ext}, _log()
        await asyncio.wait_for(server.prepare_extensions(), 10)

    asyncio.run(run())
    assert world.version() == (0, 4, 0)


def test_one_broken_entry_doesnt_affect_the_others(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch, {"Bad": {"repo": "x"}, "Worse": {"repo": "a/b", "paths": 5}} | MODS)
    world.publish("0.4.0")

    async def run():
        await world.ext.check()
        await world.ext.prepare()

    asyncio.run(run())
    assert world.version() == (0, 4, 0)
    assert len([x for x in world.bot.messages if x[0] == "alert"]) == 2


@pytest.mark.parametrize("status, messages", [(404, 1), (403, 0), (500, 0)])
def test_only_a_missing_repository_is_reported(tmp_path, monkeypatch, status, messages):
    import aiohttp
    world = _World(tmp_path, monkeypatch, MODS)

    async def refuse(*_):
        raise aiohttp.ClientResponseError(SimpleNamespace(real_url="x"), (), status=status, message="no")

    monkeypatch.setattr(ModUpdater, "_releases", refuse)

    async def run():
        await world.ext.check()
        await world.ext.check()

    asyncio.run(run())
    assert len(world.bot.messages) == messages


def test_only_the_configured_number_of_zips_is_kept(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch, MODS)

    async def run():
        for version in ("0.1.0", "0.2.0", "0.3.0"):
            world.publish(version)
            await world.ext.check()

    asyncio.run(run())
    assert sorted(x.name for x in (tmp_path / "cache" / "AH-6L").iterdir()) == ["0.2.0.zip", "0.3.0.zip"]


@pytest.mark.parametrize("private", [True, False])
def test_the_token_goes_to_github_only_and_only_for_private_mods(tmp_path, monkeypatch, private):
    """Two real servers: the API redirects the download to another host, which must not see the token."""
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    world = _World(tmp_path, monkeypatch, {})
    monkeypatch.undo()
    monkeypatch.setattr(ModUpdater, "bot", world.bot)
    config_dir = str(tmp_path / "config")
    utils.set_password("modupdater_github", "s3cret\n", config_dir)
    world.ext.node = SimpleNamespace(proxy=None, proxy_auth=None, config_dir=config_dir)
    data, seen = _zip(), {}
    spec = _spec(private=private)

    async def run():
        async def file(request):
            seen["file"] = request.headers.get("Authorization")
            return web.Response(body=data)

        async def api(request):
            seen["api"] = request.headers.get("Authorization"), request.headers["Accept"]
            raise web.HTTPFound(files.make_url("/signed"))

        file_app, api_app = web.Application(), web.Application()
        file_app.router.add_get("/signed", file)
        api_app.router.add_get("/asset", api)
        async with TestServer(file_app) as files, TestServer(api_app) as github:
            answer = _release("v0.4.0", data)
            answer["assets"][0]["url" if private else "browser_download_url"] = str(github.make_url("/asset"))
            async with world.ext._session() as session:
                return await world.ext._fetch(session, spec, select_release(spec, [answer], NOW))

    assert asyncio.run(run()).read_bytes() == data
    assert seen == {"api": ("Bearer s3cret" if private else None, "application/octet-stream"), "file": None}


def test_private_mod_without_a_token_is_reported(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch, {})
    world.ext.node.config_dir = str(tmp_path / "config")
    with pytest.raises(ModError, match="no GitHub token"):
        world.ext._headers(_spec(private=True), "x")


@pytest.mark.parametrize("status, messages", [(401, 1), (403, 1), (404, 1), (500, 0)])
def test_a_refused_token_is_reported_once(tmp_path, monkeypatch, status, messages):
    import aiohttp
    world = _World(tmp_path, monkeypatch, {"AH-6L": MODS["AH-6L"] | {"private": True}})

    async def refuse(*_):
        raise aiohttp.ClientResponseError(SimpleNamespace(real_url="x"), (), status=status, message="no")

    monkeypatch.setattr(ModUpdater, "_releases", refuse)

    async def run():
        await world.ext.check()
        await world.ext.check()

    asyncio.run(run())
    assert len(world.bot.messages) == messages
