from __future__ import annotations

import aiohttp
import asyncio
import os
import time

from core import Extension, Server, Status, utils
from discord.ext import tasks
from pathlib import Path
from typing import ClassVar
from typing_extensions import override

from .updater import ModError, ModSpec, ModStore, Release, same_version, select_release, sha256_of, version_text

__all__ = ["ModUpdater"]

#: the largest download accepted
MAX_DOWNLOAD_BYTES = 4 * 1024 ** 3
#: give up on a download when nothing arrives for this long. There is no limit on the total time.
STALL_SECONDS = 120
#: name of the GitHub token in the bot's secret store. It is only sent for mods marked as private.
TOKEN_KEY = "modupdater_github"


class ModUpdater(Extension):
    """Keeps aircraft mods of one instance on the latest GitHub release.

    A background job downloads, checks and unpacks new versions while the server runs. ``prepare``, which
    the bot calls while DCS is down, swaps them in. A server start therefore never waits for the network,
    and no problem in here ever keeps a server from starting.
    """

    CONFIG_DICT = {
        "minutes": {
            "type": int,
            "label": "Minutes between checks",
            "default": 60,
            "required": False
        }
    }

    #: every enabled instance of this node; the one background job works through all of them
    _instances: ClassVar[dict[str, "ModUpdater"]] = {}
    #: two servers must not download the same file at once
    _download_lock: ClassVar[asyncio.Lock] = asyncio.Lock()

    def __init__(self, server: Server, config: dict):
        self.store = ModStore(server.instance.home)
        # staging and swapping must not overlap
        self._mods_lock = asyncio.Lock()
        self._reported: dict[str, str] = {}
        self._last_check: float | None = None
        super().__init__(server, config)
        if self.enabled:
            type(self)._instances[server.name] = self

    # --- configuration -----------------------------------------------------------------------------

    @property
    def cache(self) -> Path:
        path = self.config.get("cache", r"%USERPROFILE%\Documents\ModUpdater")
        return Path(os.path.expandvars(path))

    async def _specs(self) -> list[ModSpec]:
        """Every usable entry below ``mods``. A broken one is reported and doesn't affect the others."""
        specs = []
        owned: dict[str, str] = {}
        for name, config in (self.config.get("mods") or {}).items():
            config = config or {}
            if not config.get("enabled", True):
                continue
            try:
                spec = ModSpec.from_config(name, config)
                for path in spec.paths:
                    other = owned.setdefault(str(path).lower(), spec.name)
                    if other != spec.name:
                        raise ModError(f"{spec.name}: {path} already belongs to {other}")
                specs.append(spec)
            except (ModError, TypeError, ValueError, AttributeError) as ex:
                await self._report(str(name), str(ex))
        return specs

    # --- messages ----------------------------------------------------------------------------------

    async def _report(self, name: str, message: str) -> None:
        """Log a problem and tell the admins once; the hourly check would otherwise repeat itself."""
        if self._reported.get(name) == message:
            return
        self._reported[name] = message
        self.log.error(f"  => {self.name}: {message}")
        try:
            await self.bot.alert(title="Mod update problem", message=message, server=self.server, mention=False)
        except Exception as ex:
            self.log.warning(f"  => {self.name}: couldn't send the message to Discord: {ex}")

    async def _announce(self, message: str) -> None:
        self.log.info(f"  => {self.name}: {message}")
        try:
            await self.bot.audit(message=message, server=self.server)
        except Exception as ex:
            self.log.warning(f"  => {self.name}: couldn't send the message to Discord: {ex}")

    # --- network -----------------------------------------------------------------------------------

    def _session(self) -> aiohttp.ClientSession:
        return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, connect=30, sock_read=STALL_SECONDS),
                                     raise_for_status=True)

    def _headers(self, spec: ModSpec, accept: str) -> dict[str, str]:
        headers = {"Accept": accept}
        if spec.private:
            try:
                token = utils.get_password(TOKEN_KEY, self.node.config_dir).strip()
            except ValueError:
                token = ""
            if not token:
                raise ModError(f"{spec.name}: {spec.repo} is private, but there is no GitHub token named {TOKEN_KEY} "
                               f"on this node")
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def _releases(self, session: aiohttp.ClientSession, spec: ModSpec) -> list[dict]:
        url = f"https://api.github.com/repos/{spec.repo}/releases?per_page=50"
        async with session.get(url, headers=self._headers(spec, "application/vnd.github+json"),
                               proxy=self.node.proxy, proxy_auth=self.node.proxy_auth) as response:
            return await response.json()

    async def _fetch(self, session: aiohttp.ClientSession, spec: ModSpec, release: Release) -> Path:
        """The checked zip of *release*, from the cache if it is already there."""
        folder = self.cache / spec.name
        target = folder / f"{version_text(release.version)}.zip"
        if release.size > MAX_DOWNLOAD_BYTES:
            raise ModError(f"{spec.name}: {release.asset} is larger than {MAX_DOWNLOAD_BYTES // 1024 ** 3} GB")
        if target.exists():
            if await self._intact(target, release):
                return target
            await asyncio.to_thread(target.unlink)
        await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
        part = target.with_suffix(".part")
        self.log.info(f"  => {self.name}: downloading {release.asset} ({release.size / 1024 ** 2:.0f} MB) ...")
        try:
            received = 0
            with open(part, "wb") as file:
                # GitHub redirects to its file server; aiohttp doesn't pass the token on to another host
                async with session.get(release.url, headers=self._headers(spec, "application/octet-stream"),
                                       proxy=self.node.proxy,
                                       proxy_auth=self.node.proxy_auth) as response:
                    async for chunk in response.content.iter_chunked(1024 * 1024):
                        received += len(chunk)
                        if received > release.size:
                            raise ModError(f"{spec.name}: {release.asset} is larger than GitHub said")
                        await asyncio.to_thread(file.write, chunk)
            if not await self._intact(part, release):
                raise ModError(f"{spec.name}: the download of {release.asset} is incomplete or damaged")
            await asyncio.to_thread(os.replace, part, target)
        finally:
            part.unlink(missing_ok=True)
        return target

    @staticmethod
    async def _intact(path: Path, release: Release) -> bool:
        if path.stat().st_size != release.size:
            return False
        return release.sha256 is None or await asyncio.to_thread(sha256_of, path) == release.sha256

    async def _prune(self, spec: ModSpec, current: Path) -> None:
        """Keep *current* and the newest other zips, ``keep`` in total."""
        others = sorted((x for x in current.parent.glob("*.zip") if x != current),
                        key=lambda x: x.stat().st_mtime, reverse=True)
        for path in others[max(int(self.config.get("keep", 2)), 1) - 1:]:
            await asyncio.to_thread(path.unlink)

    # --- background --------------------------------------------------------------------------------

    @tasks.loop(minutes=1)
    async def schedule(self):
        for ext in list(type(self)._instances.values()):
            minutes = max(int(ext.config.get("minutes", 60)), 5)
            if not ext.enabled or (ext._last_check is not None
                                   and time.monotonic() - ext._last_check < minutes * 60):
                continue
            ext._last_check = time.monotonic()
            try:
                await ext.check()
            except Exception:
                ext.log.exception(f"  => {ext.name}: the check for updates failed")

    async def check(self) -> None:
        """Get every new version ready. Changes nothing that DCS uses."""
        async with type(self)._download_lock:
            async with self._session() as session:
                for spec in await self._specs():
                    try:
                        await self._check_mod(session, spec)
                    except ModError as ex:
                        await self._report(spec.name, str(ex))
                    except aiohttp.ClientResponseError as ex:
                        if spec.private and ex.status in (401, 403, 404):
                            await self._report(spec.name, f"{spec.name}: GitHub answered {ex.status} for the private "
                                                          f"repository {spec.repo}. The token may have expired, or it "
                                                          f"can't read this repository.")
                        elif ex.status == 404:
                            await self._report(spec.name, f"{spec.name}: GitHub doesn't show a public repository or "
                                                          f"file for {spec.repo}")
                        else:
                            self.log.warning(f"  => {self.name}: {spec.name}: GitHub answered {ex.status} {ex.message}")
                    except (aiohttp.ClientError, TimeoutError) as ex:
                        # GitHub or the line is down. The next check tries again, so nobody needs a message.
                        self.log.warning(f"  => {self.name}: {spec.name}: couldn't reach GitHub: "
                                         f"{type(ex).__name__} {ex}")
                    except OSError as ex:
                        await self._report(spec.name, f"{spec.name}: {ex}")

    async def _check_mod(self, session: aiohttp.ClientSession, spec: ModSpec) -> None:
        release = select_release(spec, await self._releases(session, spec))
        if release is None:
            return
        async with self._mods_lock:
            if not await asyncio.to_thread(self.store.needs, spec, release):
                # for example after a pin was removed again, or the mod was updated by hand
                await asyncio.to_thread(self.store.discard_staged, spec)
                self._reported.pop(spec.name, None)
                return
            if same_version(self.store.staged(spec), release.version):
                return
        archive = await self._fetch(session, spec, release)
        async with self._mods_lock:
            await asyncio.to_thread(self.store.stage, spec, release, archive)
        await self._prune(spec, archive)
        self._reported.pop(spec.name, None)
        await self._announce(f"{spec.name} {version_text(release.version)} is ready and will be installed "
                             f"at the next server start.")

    # --- server start ------------------------------------------------------------------------------

    async def _dcs_running(self) -> bool:
        # Not server.is_running(): that takes the server's lock, which prepare_extensions() holds while it
        # calls us, so the start would wait for itself forever.
        return await asyncio.to_thread(
            lambda: next(utils.find_process("DCS_server.exe|DCS.exe", self.server.instance.name), None)) is not None

    @override
    async def prepare(self) -> bool:
        # the bot also calls this when somebody enables the extension while DCS is running
        if self.server.status in (Status.LOADING, Status.SHUTDOWN) and not await self._dcs_running():
            if self._mods_lock.locked():
                self.log.info(f"  => {self.name}: still unpacking an update, it will be installed next time.")
            else:
                async with self._mods_lock:
                    await self._apply_all()
        return await super().prepare()

    async def _apply_all(self) -> None:
        try:
            for name in await asyncio.to_thread(self.store.recover):
                self.log.warning(f"  => {self.name}: an update of {name} was cut off, restored the old version.")
        except Exception as ex:
            await self._report("recover", f"an update was cut off and the old version couldn't be restored: {ex}")
            return
        for spec in await self._specs():
            try:
                version = self.store.staged(spec)
                if version is None or (spec.pinned and not same_version(spec.pinned, version)):
                    continue
                old, new = await asyncio.to_thread(self.store.apply, spec)
                await self._announce(f"{spec.name} updated from {version_text(old)} to {version_text(new)}."
                                     if old else f"{spec.name} {version_text(new)} installed.")
            except Exception as ex:
                await self._report(spec.name, str(ex))
                if self.store.journal_file.exists():
                    return

    @override
    async def disable(self) -> bool:
        """Stops updating. The mods stay, because missions may need them."""
        type(self)._instances.pop(self.server.name, None)
        return await super().disable()

    # --- status embed ------------------------------------------------------------------------------

    @override
    async def render(self, param: dict | None = None) -> dict:
        lines = []
        for spec in await self._specs():
            version = await asyncio.to_thread(self.store.installed, spec)
            if version:
                lines.append(f"{spec.name} {version_text(version)}")
        if not lines:
            raise NotImplementedError()
        return await super().render(param) | {"name": "Mods", "value": "\n".join(lines)}

    @override
    async def render_public(self, param: dict | None = None) -> dict:
        return await self.render(param) | {"withheld": 0}
