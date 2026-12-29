"""The file side of ModUpdater: choose a release, verify it, unpack it, swap it in.

Nothing here knows about Discord, DCS or the bot, so all of it can be tested on a temporary folder.

An update has two halves. ``stage`` is slow (it reads a zip of a gigabyte or more) and touches nothing
DCS uses, so it runs while the server is up. ``apply`` only renames folders on one volume, so it is
quick enough to run in front of a server start, and it puts the old version back if a rename fails.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import zipfile

from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

__all__ = ["ModError", "ModSpec", "Release", "ModStore", "parse_version", "same_version", "version_text", "select_release",
           "sha256_of", "MAX_UNPACKED_BYTES"]

#: a zip that unpacks to more than this is refused
MAX_UNPACKED_BYTES = 12 * 1024 ** 3

#: the only places in Saved Games a mod may own
_ALLOWED_ROOTS = (("mods", "aircraft"), ("mods", "tech"), ("mods", "services"), ("scripts", "hooks"))

_VERSION = re.compile(r"\d+(?:\.\d+)+")
# anywhere on a line, because some mods write several fields on one, but not in a comment
_ENTRY_VERSION = re.compile(r"""^(?:(?!--).)*?(?<![\w.])version\s*=\s*["']([^"']*)["']""", re.MULTILINE)
_REPO = re.compile(r"^(?:https?://github\.com/)?([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", re.IGNORECASE)
_SAFE_NAME = re.compile(r"^[\w][\w .-]*$")


class ModError(Exception):
    """A problem with one mod. The installed version is still in place."""


def parse_version(text: object) -> tuple[int, ...] | None:
    """The last dotted number in *text*: ``ah-6l-v.0.4.0`` -> ``(0, 4, 0)``, ``F-111F 1.39`` -> ``(1, 39)``."""
    found = _VERSION.findall(str(text or ""))
    return tuple(int(x) for x in found[-1].split(".")) if found else None


def same_version(a: tuple[int, ...] | None, b: tuple[int, ...] | None) -> bool:
    return a is not None and b is not None and _pad(a) == _pad(b)


def _pad(version: tuple[int, ...]) -> tuple[int, ...]:
    """``1.4`` and ``1.4.0`` are the same version."""
    parts = list(version)
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def version_text(version: tuple[int, ...] | None) -> str:
    return ".".join(str(x) for x in version) if version else "unknown"


@dataclass(frozen=True)
class Release:
    version: tuple[int, ...]
    tag: str
    asset: str
    url: str
    size: int
    sha256: str | None
    published: datetime


@dataclass(frozen=True)
class ModSpec:
    """One entry below ``mods:`` in the configuration."""
    name: str
    repo: str
    asset: re.Pattern
    paths: tuple[PurePosixPath, ...]
    pinned: tuple[int, ...] | None = None
    delay: timedelta = timedelta(0)
    private: bool = False

    @classmethod
    def from_config(cls, name: str, config: dict[str, Any]) -> "ModSpec":
        name = str(name)
        if not _SAFE_NAME.match(name):
            raise ModError(f"{name!r} can't be used as a mod name")
        match = _REPO.match(str(config.get("repo") or ""))
        if not match:
            raise ModError(f"{name}: repo has to be a GitHub repository, like owner/name")
        try:
            asset = re.compile(config.get("asset") or r"\.zip$", re.IGNORECASE)
        except re.error as ex:
            raise ModError(f"{name}: asset is not a valid pattern: {ex}")
        paths = tuple(cls._owned_path(name, x) for x in config.get("paths") or [f"Mods/aircraft/{name}"])
        pinned = None
        # quoted or not, YAML may hand over 1.39 as a float; 1.40 would arrive as 1.4, which is why the
        # README asks for quotes
        if config.get("version") not in (None, "", "latest"):
            pinned = parse_version(config["version"])
            if not pinned:
                raise ModError(f"{name}: version has to look like \"1.2.3\" or be \"latest\"")
        return cls(name, f"{match[1]}/{match[2]}", asset, paths, pinned,
                   timedelta(hours=float(config.get("delay_hours") or 0)), bool(config.get("private")))

    @staticmethod
    def _owned_path(name: str, value: object) -> PurePosixPath:
        text = str(value).replace("\\", "/").strip("/")
        path = PurePosixPath(text)
        parts = path.parts
        if (len(parts) != 3 or any(x in ("", ".", "..") or ":" in x for x in parts)
                or tuple(x.lower() for x in parts[:2]) not in _ALLOWED_ROOTS):
            raise ModError(f"{name}: {value!r} is not allowed. Use one item below Mods/aircraft, Mods/tech, "
                           f"Mods/Services or Scripts/Hooks")
        return path


def select_release(spec: ModSpec, releases: Iterable[dict], now: datetime | None = None) -> Release | None:
    """The release *spec* should be on, from GitHub's ``/releases`` answer, or ``None``.

    Drafts and pre-releases never count, except that a pin may name a pre-release. A release without
    exactly one matching asset is an error only when it would have been chosen.
    """
    now = now or datetime.now(timezone.utc)
    best: tuple[tuple[int, ...], dict, datetime] | None = None
    for release in releases:
        if release.get("draft") or (release.get("prerelease") and not spec.pinned):
            continue
        version = parse_version(release.get("tag_name")) or parse_version(release.get("name"))
        if not version or not release.get("published_at"):
            continue
        published = datetime.fromisoformat(release["published_at"].replace("Z", "+00:00"))
        if spec.pinned:
            if not same_version(version, spec.pinned):
                continue
        elif published + spec.delay > now:
            continue
        if best is None or _pad(version) > _pad(best[0]):
            best = version, release, published
    if best is None:
        if spec.pinned:
            raise ModError(f"{spec.name}: {spec.repo} has no release {version_text(spec.pinned)}")
        return None
    version, release, published = best
    assets = [x for x in release.get("assets") or [] if spec.asset.search(x.get("name") or "")]
    if len(assets) != 1:
        raise ModError(f"{spec.name}: release {release['tag_name']} has {len(assets)} files matching "
                       f"{spec.asset.pattern!r}, expected 1")
    digest = assets[0].get("digest") or ""
    # a token isn't accepted by the browser address, only by the API's address of the same file
    url = assets[0]["url" if spec.private else "browser_download_url"]
    return Release(version, release["tag_name"], assets[0]["name"], url,
                   int(assets[0]["size"]), digest[7:].lower() if digest.startswith("sha256:") else None, published)


def sha256_of(path: str | Path) -> str:
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _remove(path: Path) -> None:
    def writable(func, target, _):
        os.chmod(target, stat.S_IWUSR | stat.S_IRUSR)
        func(target)

    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, onerror=writable)
    elif path.exists() or path.is_symlink():
        os.chmod(path, stat.S_IWUSR | stat.S_IRUSR)
        path.unlink()


class ModStore:
    """The mods of one DCS instance: what is installed, what is staged, and the last version replaced.

    Everything it keeps is below ``<home>/ModUpdater``, on the same volume as the ``Mods`` folder, so a
    swap is a rename. DCS doesn't look there.
    """

    def __init__(self, home: str | Path):
        home = os.path.abspath(home)
        # these mods nest deeply, and the staging folder makes every path longer still
        if os.name == "nt" and not home.startswith("\\\\"):
            home = "\\\\?\\" + home
        self.home = Path(home)
        self.root = self.home / "ModUpdater"
        self.state_file = self.root / "state.json"
        self.journal_file = self.root / "swap.json"

    # --- small files -------------------------------------------------------------------------------

    @staticmethod
    def _read(path: Path) -> dict:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _write(path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        with open(temp, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, path)

    # --- what is there -----------------------------------------------------------------------------

    def installed(self, spec: ModSpec) -> tuple[int, ...] | None:
        """The version on disk, or ``None``. Works for a mod somebody copied in by hand, too."""
        main = self.home / spec.paths[0]
        if not main.exists():
            return None
        entry = main / "entry.lua"
        on_disk = self._entry_version(entry.read_text(encoding="utf-8", errors="replace")) if entry.is_file() else None
        recorded = parse_version(self._read(self.state_file).get(spec.name, {}).get("version"))
        # the files win over our own note: somebody may have replaced the mod by hand
        return on_disk or recorded

    def complete(self, spec: ModSpec) -> bool:
        return all((self.home / x).exists() for x in spec.paths)

    @staticmethod
    def _entry_version(text: str) -> tuple[int, ...] | None:
        match = _ENTRY_VERSION.search(text)
        return parse_version(match[1]) if match else None

    def needs(self, spec: ModSpec, release: Release) -> bool:
        """Whether *release* should replace what is installed. Only a pin may go to an older version."""
        current = self.installed(spec)
        if current is None or not self.complete(spec):
            return True
        if same_version(current, release.version):
            return False
        return spec.pinned is not None or _pad(release.version) > _pad(current)

    def _staged_dir(self, spec: ModSpec) -> Path:
        return self.root / "staged" / spec.name

    def staged(self, spec: ModSpec) -> tuple[int, ...] | None:
        """The version that is unpacked, checked and ready to swap in."""
        ready = self._read(self._staged_dir(spec) / "ready.json")
        if ready.get("paths") != [str(x) for x in spec.paths]:
            return None
        return parse_version(ready.get("version"))

    def discard_staged(self, spec: ModSpec) -> None:
        _remove(self._staged_dir(spec))

    # --- stage -------------------------------------------------------------------------------------

    @staticmethod
    def _locate(spec: ModSpec, files: dict[str, zipfile.ZipInfo]) -> dict[PurePosixPath, str]:
        """Where each owned path sits in the archive.

        Developers pack from different levels: ``Mods/aircraft/X/...``, ``X/...``, or either of those
        inside one more folder. The most complete spelling wins.
        """
        lowered = [x.lower() for x in files]
        wrappers = [""] + sorted({x.split("/", 1)[0] + "/" for x in lowered if "/" in x})
        found: dict[PurePosixPath, str] = {}
        for path in spec.paths:
            parts = [x.lower() for x in path.parts]
            for depth in range(len(parts)):
                tail = "/".join(parts[depth:])
                hits = [w + tail for w in wrappers
                        if any(x == w + tail or x.startswith(w + tail + "/") for x in lowered)]
                if len(hits) > 1:
                    raise ModError(f"{spec.name}: the zip contains {path} more than once")
                if hits:
                    found[path] = hits[0]
                    break
            else:
                raise ModError(f"{spec.name}: the zip doesn't contain {path}")
        return found

    def stage(self, spec: ModSpec, release: Release, archive: str | Path) -> None:
        """Unpack *archive* next to the live mods and check it. The live mods aren't touched."""
        target = self._staged_dir(spec)
        _remove(target)
        try:
            with zipfile.ZipFile(archive) as zfile:
                files: dict[str, zipfile.ZipInfo] = {}
                for info in zfile.infolist():
                    name = info.filename.replace("\\", "/")
                    parts = PurePosixPath(name).parts
                    if name.startswith("/") or ".." in parts or any(":" in x for x in parts):
                        raise ModError(f"{spec.name}: the zip contains an unsafe path: {info.filename!r}")
                    if stat.S_ISLNK(info.external_attr >> 16):
                        raise ModError(f"{spec.name}: the zip contains a link: {info.filename!r}")
                    if not info.is_dir() and not name.endswith("/"):
                        files[name] = info
                located = self._locate(spec, files)
                wanted: list[tuple[zipfile.ZipInfo, Path]] = []
                for path, inside in located.items():
                    for name, info in files.items():
                        if name.lower() == inside:
                            wanted.append((info, target / "files" / path))
                        elif name.lower().startswith(inside + "/"):
                            wanted.append((info, target / "files" / path / name[len(inside) + 1:]))
                total = sum(info.file_size for info, _ in wanted)
                if total > MAX_UNPACKED_BYTES:
                    raise ModError(f"{spec.name}: the zip unpacks to {total / 1024 ** 3:.1f} GB, which is too much")
                self.root.mkdir(parents=True, exist_ok=True)
                if shutil.disk_usage(self.root).free < total + 1024 ** 3:
                    raise ModError(f"{spec.name}: not enough free disk space to unpack the update")
                for info, out in wanted:
                    out.parent.mkdir(parents=True, exist_ok=True)
                    # reading to the end is what makes zipfile compare the CRC
                    with zfile.open(info) as source, open(out, "wb") as sink:
                        shutil.copyfileobj(source, sink, 1024 * 1024)
            self._check_version(spec, release, target / "files" / spec.paths[0] / "entry.lua")
            self._write(target / "ready.json", {
                "version": version_text(release.version), "tag": release.tag, "sha256": release.sha256,
                "paths": [str(x) for x in spec.paths]
            })
        except ModError:
            _remove(target)
            raise
        except (zipfile.BadZipFile, EOFError, NotImplementedError, RuntimeError) as ex:
            _remove(target)
            raise ModError(f"{spec.name}: {release.asset} is damaged: {ex}") from ex
        except BaseException:
            with suppress(OSError):
                _remove(target)
            raise

    def _check_version(self, spec: ModSpec, release: Release, entry: Path) -> None:
        if not entry.is_file():
            if spec.paths[0].parts[1].lower() == "aircraft":
                raise ModError(f"{spec.name}: the zip has no entry.lua in {spec.paths[0]}")
            return
        inside = self._entry_version(entry.read_text(encoding="utf-8", errors="replace"))
        if inside and not same_version(inside, release.version):
            raise ModError(f"{spec.name}: release {release.tag} contains version {version_text(inside)}")

    # --- apply -------------------------------------------------------------------------------------

    def recover(self) -> list[str]:
        """Undo a swap that was cut off, for example by a power loss. Returns the mods put back."""
        journal = self._read(self.journal_file)
        if not journal:
            return []
        self._roll_back(journal)
        return [journal["mod"]]

    def _roll_back(self, journal: dict) -> None:
        backup = self.root / "previous" / journal["mod"]
        for item in journal["paths"]:
            live, old = self.home / item["path"], backup / "files" / item["path"]
            if old.exists():
                _remove(live)
                live.parent.mkdir(parents=True, exist_ok=True)
                os.rename(old, live)
            elif not item["existed"]:
                _remove(live)
        self.journal_file.unlink(missing_ok=True)

    def apply(self, spec: ModSpec) -> tuple[tuple[int, ...] | None, tuple[int, ...]]:
        """Swap the staged version in. Only call this while DCS is down. Returns (old, new) version."""
        if self.journal_file.exists():
            # the backup may be the only copy of the old version, so it must not be cleared
            raise ModError(f"{spec.name}: an earlier update was cut off and hasn't been undone yet")
        staged = self._staged_dir(spec)
        version = self.staged(spec)
        if version is None:
            raise ModError(f"{spec.name}: no update is ready")
        ready = self._read(staged / "ready.json")
        old = self.installed(spec)
        backup = self.root / "previous" / spec.name
        try:
            _remove(backup)
        except OSError as ex:
            raise ModError(f"{spec.name}: can't clear the previous backup: {ex}") from ex
        journal = {"mod": spec.name,
                   "paths": [{"path": str(x), "existed": (self.home / x).exists()} for x in spec.paths]}
        self._write(self.journal_file, journal)
        try:
            for path in spec.paths:
                live, kept = self.home / path, backup / "files" / path
                if live.exists():
                    kept.parent.mkdir(parents=True, exist_ok=True)
                    os.rename(live, kept)
                live.parent.mkdir(parents=True, exist_ok=True)
                os.rename(staged / "files" / path, live)
        except OSError as ex:
            self._roll_back(journal)
            raise ModError(f"{spec.name}: the update couldn't be installed, kept "
                           f"{version_text(old)}: {ex}") from ex
        self.journal_file.unlink()
        state = self._read(self.state_file)
        state[spec.name] = {"version": version_text(version), "tag": ready.get("tag"), "sha256": ready.get("sha256"),
                            "previous": version_text(old), "installed": datetime.now(timezone.utc).isoformat()}
        self._write(self.state_file, state)
        with suppress(OSError):
            _remove(staged)
        return old, version
