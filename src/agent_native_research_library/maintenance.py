"""Operator maintenance: backup, restore, relocate, archive verification, reindex (rebuild from
archive).

The archive is content-addressed and immutable; the RAGFlow index is *derived* data and can be
rebuilt from it at any time (``reindex``). Backups never include secrets.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import text_index
from .acquisition.maintenance import (
    check_store,
    closing_store,
    copy_store,
    has_store,
    hosts_stopped,
    reopen_store,
)
from .config import Config
from .library import MOVED_TO_FILE, Library, LibraryError, unix_uid
from .ragflow import RagflowError
from .registry import (
    OWNERS,
    Registry,
    _refuse_if_moved,
    _relocation,
    copy_registry,
    how_to_upgrade,
    pending_migrations,
    require_current,
)
from .schemas import VersionState, utcnow
from .service import index_facts, retry_job
from .storage import (
    DIGEST_RE,
    Archive,
    _fsync_path,
    check_home,
    data_dir,
    data_file,
    hash_file,
    shared,
)
from .survey_intake import INBOX, _inbox

MANIFEST = "manifest.json"
# The folders of a library that ``relocate`` copies, and what it takes from them.
MOVED = ("archive", "metadata", "native", "acquisition-v2")
COPIED = ("archive", "metadata", "native/pdfium", "acquisition-v2/staging")
MOVE_LOCK = ".relocate.lock"


def _originals(c: sqlite3.Connection) -> list[tuple[str, str | None]]:
    """Digest and media type of what each version archived, and of the accepted files that no
    worker has imported yet (no media type)."""
    return [
        (r[0], r[1])
        for r in c.execute(
            "SELECT digest, media_type FROM versions WHERE digest IS NOT NULL UNION ALL "
            "SELECT DISTINCT digest, NULL FROM survey_items JOIN jobs USING(job_id) "
            "WHERE digest IS NOT NULL AND state!='succeeded'"
        )
    ]


def _places(home: Path, digest: str, media_type: str | None) -> list[Path]:
    """Where an original can lie, in the order in which a worker takes it: an accepted file waits
    in the inbox, or was archived before a crash."""
    archive = Archive(home)
    kinds = [media_type] if media_type else ["application/pdf", "text/plain"]
    inbox = [] if media_type else [home / "archive" / INBOX / digest]
    return inbox + [archive.artifact_path(digest, kind) for kind in kinds]


def _check_files(home: Path, originals: list[tuple[str, str | None]]) -> dict[str, Any]:
    """Re-hash these originals in the library, or the copy of one, at ``home``."""
    missing: set[str] = set()
    corrupt: set[str] = set()
    distinct = set(originals)
    for digest, media_type in distinct:
        for path in _places(home, digest, media_type):
            if not path.is_file():  # a worker passes over anything else as well
                continue
            try:
                sound = hash_file(path) == digest
            except FileNotFoundError:  # a worker just moved it to the next place
                continue
            if not sound:
                corrupt.add(digest)
            break
        else:
            missing.add(digest)
    return {
        "artifacts": sum(media_type is not None for _, media_type in distinct),
        "versions": sum(media_type is not None for _, media_type in originals),
        "pending": sum(media_type is None for _, media_type in distinct),
        "missing": sorted(missing),
        "corrupt": sorted(corrupt),
        "ok": not missing and not corrupt,
    }


def verify_archive(lib: Library, only: set[str] | None = None) -> dict[str, Any]:
    """Re-hash the originals (all, or just the digests in ``only``) that the registry names:
    archived ones and accepted ones still waiting for a worker (``pending``). Read-only."""
    with lib.registry.read() as c:
        originals = _originals(c)
    return _check_files(
        lib.cfg.home, [x for x in originals if only is None or (x[1] and x[0] in only)]
    )


_STAMP_RE = re.compile(r"^\d{8}T\d{6}Z$")


def _snapshot(registry: Path) -> sqlite3.Connection:
    """A backed-up registry nobody writes to: readable from read-only media as well."""
    return sqlite3.connect(registry.absolute().as_uri() + "?immutable=1", uri=True)


def _damage(registry: Path) -> str | None:
    """The first problem found in a registry snapshot, else None. To SQLite an empty file is a
    sound database."""
    with contextlib.closing(_snapshot(registry)) as db:
        try:
            found = str(db.execute("PRAGMA integrity_check(1)").fetchone()[0])
            if found == "ok" and not db.execute("SELECT 1 FROM schema_migrations").fetchone():
                found = "it holds no registry"
        except sqlite3.DatabaseError as exc:
            return str(exc)
    return None if found == "ok" else found


def _read_library_id(db: sqlite3.Connection) -> str | None:
    """The id of the library that a registry belongs to."""
    row = db.execute("SELECT value FROM library_meta WHERE key='library_id'").fetchone()
    return row and row[0]


def _identity(db: sqlite3.Connection) -> tuple[str | None, list[int]]:
    """Which library a registry belongs to, and its schema."""
    schema = db.execute("SELECT version FROM schema_migrations ORDER BY version")
    return _read_library_id(db), [r[0] for r in schema]


def _library_id(registry: Path) -> str | None:
    with contextlib.closing(_snapshot(registry)) as db:
        try:
            return _read_library_id(db)
        except sqlite3.DatabaseError:
            return None


def _set_meta(db: sqlite3.Connection, key: str, value: str) -> None:
    db.execute(
        "INSERT INTO library_meta (key,value,updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, value, utcnow()),
    )


def _contents(backup: Path) -> tuple[bool, set[str], set[str]] | None:
    """Whether a backup includes the archive, and digests of originals (and "registry" for the
    registry itself): those that may be got back from it, by hand if need be; those that it gives
    back for sure. These were found sound when it was made and are in their places, or its registry
    does not name them, as when they were accepted meanwhile, and they are sound now. Where the
    registry is damaged or nobody checked it, any file may be wanted and nothing is sure.
    None if it cannot be read, or its manifest is not of the kind that this tool writes."""

    def unreadable(exc: OSError) -> None:
        raise exc

    files: dict[str, list[str]] = {}

    def damaged(digest: str) -> bool:
        return all(hash_file(Path(p)) != digest for p in files[digest])

    try:
        manifest = json.loads((backup / MANIFEST).read_text())
        full = manifest["includes_archive"]
        corrupt, missing = set(manifest["archive_corrupt"]), set(manifest["archive_missing"])
        for folder, _, names in os.walk(backup / "archive", onerror=unreadable) if full else []:
            for name in names:
                if DIGEST_RE.fullmatch(digest := Path(name).stem):
                    files.setdefault(digest, []).append(os.path.join(folder, name))
        if manifest.get("registry_damage", "not checked"):
            return full, {"registry", *files}, set()
        with contextlib.closing(_snapshot(backup / "registry.sqlite3")) as db:
            originals = _originals(db)
        unnamed = files.keys() - {digest for digest, _ in originals}
        # Found damaged then: another copy may be sound, or somebody has repaired it.
        bad = {d for d in (corrupt & files.keys()) | unnamed if damaged(d)}
    except (OSError, ValueError, KeyError, TypeError, sqlite3.DatabaseError):
        return None
    placed = {
        digest
        for digest, media_type in originals
        if any(str(p) in files.get(digest, ()) for p in _places(backup, digest, media_type))
    }
    return (
        full,
        {"registry", *files} - bad,
        {"registry", *placed} - corrupt - missing | unnamed - bad,
    )


def prune_backups(dest_root: Path, keep: int, library_id: str, made: Path) -> list[str]:
    """Delete what the backup ``made`` just now replaces: each other one of this library and of its
    kind of which ``keep`` newer ones, and ``made`` in any case, give back all that can be got from
    it. ``made`` was checked as it was copied, so no original is lost whatever befell the others or
    the library since. Those others count as they were found when they were made: reading all of
    them again would take hours.

    Full backups (with the archive) and registry-only backups rotate separately, so a run of small
    nightly backups can never push out the only copy of the archived files. Only directories this tool
    created are eligible: a timestamp name *and* a readable manifest *and* a registry snapshot that
    names this library. Anything else in the folder is left alone (another library's backups too).
    """
    mine = {
        d: found
        for d in sorted(dest_root.iterdir())
        if d.is_dir()
        and not d.is_symlink()
        and _STAMP_RE.match(d.name)
        and (d / MANIFEST).is_file()
        and (d / "registry.sqlite3").is_file()
        and _library_id(d / "registry.sqlite3") == library_id
        and (found := _contents(d))
    }
    if made not in mine:
        return []
    full, _, checked = mine[made]
    kind = [(d, held, sure) for d, (is_full, held, sure) in mine.items() if is_full is full]
    doomed = [
        d
        for i, (d, may, _) in enumerate(kind)
        if d != made and may <= checked and sum(may <= sure for _, _, sure in kind[i + 1 :]) >= keep
    ]
    for d in doomed:
        shutil.rmtree(d)
    return [d.name for d in doomed]


def _keep_team(tmp: Path, source: Path, *homes: Path) -> None:
    """Give the directory that becomes a library the group, mode and default ACL of the team home
    among ``homes``, if there is one: every copy made in it inherits them. A folder keeps the mode
    that it has in ``source``, so a private library is refused: its team could not open it."""
    if team := next((d for d in homes if d.is_dir() and shared(d)), None):
        for name in ("archive", "metadata", "native/pdfium"):
            if (source / name).is_dir() and not shared(source / name):
                raise LibraryError(
                    "invalid_argument",
                    f"{team} is a team home, but {source / name} is private: name a private "
                    "directory, or open that library to the team first (docs/unix-upgrade.md)",
                )
        os.chown(tmp, -1, team.stat().st_gid)
        shutil.copystat(team, tmp)


def _copy_native(source: Path, target: Path) -> None:
    """Copy a quiescent native cache, preserving publication IDs and revocations.

    Skip unpublished scratch files.
    """
    if not source.is_dir():
        return
    data_dir(target, target.parent)
    if (source / "pdfium").is_dir():
        shutil.copytree(
            source / "pdfium", target / "pdfium", ignore=shutil.ignore_patterns(".staging")
        )
        for copied in (target / "pdfium").rglob("*"):
            if copied.is_file() and hash_file(copied) != hash_file(
                source / copied.relative_to(target)
            ):
                raise LibraryError("copy_failed", f"native publication mismatch: {copied}")


def _require_idle(c: sqlite3.Connection) -> None:
    busy = c.execute(
        "SELECT DISTINCT lease_owner FROM jobs WHERE state='leased' AND lease_expires>?",
        (utcnow(),),
    ).fetchall()
    if busy:
        raise LibraryError(
            "worker_busy",
            f"a worker holds a job lease ({', '.join(str(r[0]) for r in busy)}); stop the worker first",
        )


@contextlib.contextmanager
def _building(final: Path) -> Iterator[Path]:
    """A new private directory that gets the name ``final`` once everything is in it."""
    if final.exists():
        raise LibraryError("exists", f"{final} already exists")
    absent = [d for d in (final.parent, *final.parent.parents) if not d.exists()]
    final.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    prefix = f".{final.name}."
    tmp = Path(tempfile.mkdtemp(prefix=prefix, suffix=".partial", dir=final.parent))
    try:
        yield tmp
        os.replace(tmp, final)
        for folder in (final.parent, *(d.parent for d in absent)):  # every new name
            _fsync_path(folder)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def backup(
    lib: Library,
    dest_root: Path,
    *,
    include_archive: bool = False,
    include_native: bool = False,
    keep: int | None = None,
) -> dict[str, Any]:
    """Write ``dest_root/<UTC stamp>/`` (registry snapshot, metadata, manifest[, archive]).

    Built in a temp dir and renamed into place; an existing backup is never overwritten. The copied
    files are checked against the copied registry; without the archive the library's own files are.
    A backup of a damaged library is kept but reported (``ok`` false). A moved library is refused:
    its old home no longer changes.
    """
    with lib.registry.read() as c:
        _refuse_if_moved(c)
    if include_native and not include_archive:
        raise LibraryError("invalid_argument", "--include-native requires --include-archive")
    if include_native:
        with lib.registry.write() as c:
            _require_idle(c)
    if keep is not None and keep < 1:
        raise LibraryError("invalid_argument", "--keep must be at least 1")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    final = dest_root / stamp
    with _building(final) as tmp:
        if include_archive:
            # A worker moves received bytes from the inbox to their immutable archive name.
            # Pin the inbox at the SQLite snapshot. The larger permanent archive can then be
            # copied while workers and new submissions continue.
            with _inbox(lib) as inbox:
                lib.registry.backup_to(tmp / "registry.sqlite3")
                shutil.copytree(
                    inbox, tmp / "archive" / inbox.name, ignore=shutil.ignore_patterns(".*")
                )
            shutil.copytree(
                lib.cfg.archive_dir,
                tmp / "archive",
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns(inbox.name),
            )
        else:
            lib.registry.backup_to(tmp / "registry.sqlite3")
        if include_native:
            _copy_native(lib.cfg.native_dir, tmp / "native")
        meta = lib.cfg.metadata_dir
        if meta.is_dir():
            shutil.copytree(meta, tmp / "metadata")
        ver = None
        if not (damage := _damage(tmp / "registry.sqlite3")):
            with contextlib.closing(_snapshot(tmp / "registry.sqlite3")) as db:
                _refuse_if_moved(db)  # since the check above
                if include_archive:
                    ver = _check_files(tmp, _originals(db))
        ver = ver or verify_archive(lib)
        manifest = {
            "created_at": stamp,
            "format": 1,
            "includes_archive": include_archive,
            "private_host_state_included": False,
            "separate_backup_required": private_stores(lib.cfg.home),
            "includes_native": (tmp / "native").is_dir(),
            "registry_damage": damage,
            "archive_artifacts": ver["artifacts"],
            "archive_ok_at_backup": ver["ok"],
            "archive_missing": ver["missing"],
            "archive_corrupt": ver["corrupt"],
            "note": "secrets are never included; the RAGFlow index is rebuilt with `reindex`",
        }
        (tmp / MANIFEST).write_text(json.dumps(manifest, indent=1))
    out = {"path": str(final), "ok": damage is None and ver["ok"], **manifest}
    if keep is not None:  # only after success
        out["pruned"] = prune_backups(dest_root, keep, lib.registry.library_id(), final)
    return out


def restore(src: Path, home: Path) -> dict[str, Any]:
    """Restore a backup into an absent or *empty* library home; refuses to touch existing data.

    The library is built in a new directory next to ``home`` and renamed into place as a whole,
    which the system refuses once ``home`` holds anything, such as another restore or a library
    opened there meanwhile. A restore that fails removes only what it built."""
    mf = src / MANIFEST
    registry = src / "registry.sqlite3"
    if not mf.is_file() or not registry.is_file():
        raise LibraryError("invalid_backup", f"{src} is not a research-library backup")
    manifest = json.loads(mf.read_text())
    if manifest.get("includes_native") and not (src / "native").is_dir():
        raise LibraryError("invalid_backup", "missing native cache declared by manifest")
    if damage := _damage(registry):
        raise LibraryError("invalid_backup", f"the registry in {src} is damaged: {damage}")
    with contextlib.closing(_snapshot(registry)) as db:
        outdated = pending_migrations(db)
    home = home.expanduser().resolve()

    def require_empty() -> None:
        # Any leftover counts: SQLite would replay an old registry.sqlite3-wal into the new file.
        if left := sorted(p.name for p in home.iterdir()) if home.exists() else []:
            raise LibraryError(
                "not_empty",
                f"{home} is not empty ({', '.join(left[:6])}{', …' if len(left) > 6 else ''}): "
                "restore into a new directory, or move everything in it aside first",
            )

    require_empty()
    if home.is_mount():
        raise LibraryError("invalid_argument", f"{home} is a mount point: name a directory in it")
    if home.exists():
        check_home(home)
    home.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = Path(tempfile.mkdtemp(prefix=f".{home.name}.", suffix=".partial", dir=home.parent))
    try:
        _keep_team(tmp, src, home)
        for name in ("metadata", "archive"):
            if (src / name).is_dir():
                shutil.copytree(src / name, tmp / name)
        if manifest.get("includes_native"):
            _copy_native(src / "native", tmp / "native")
        shutil.copyfile(registry, tmp / "registry.sqlite3")
        _repoint_paths(tmp / "registry.sqlite3", home)
        data_file(tmp / "registry.sqlite3", 0o600)
        try:
            os.rename(tmp, home)
        except OSError:
            require_empty()
            raise
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return {
        "restored_to": str(home),
        "includes_archive": manifest.get("includes_archive", False),
        "archive_damage_at_backup": sorted(
            {*manifest.get("archive_missing", []), *manifest.get("archive_corrupt", [])}
        ),
        "next": [
            f"set library.home: {home} and remove library.registry_path if it is set (the "
            f"registry is now {home}/registry.sqlite3)",
            *(
                [f"upgrade the registry, which is of an older release: {how_to_upgrade(outdated)}"]
                * bool(outdated)
            ),
            "run verify-archive with that config",
        ],
    }


@contextlib.contextmanager
def registry_kept(db: sqlite3.Connection, dest_root: Path) -> Iterator[Path]:
    """A copy of the registry that ``db`` has open, as it is before an upgrade: in
    ``dest_root/<UTC stamp>/``, which ``restore`` takes. It gets this name when the block ends, and
    is removed if that is an error."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    manifest = {
        "created_at": stamp,
        "format": 1,
        "includes_archive": False,
        "private_host_state_included": False,
        "includes_native": False,
        "note": f"The registry before schema change {min(pending_migrations(db))}; not a "
        "standalone library.",
    }
    final = dest_root / stamp
    with _building(final) as tmp:
        copy = tmp / "registry.sqlite3"
        copy_registry(db, copy)
        if not (damage := _damage(copy)):
            with contextlib.closing(_snapshot(copy)) as copied:
                if _identity(copied) != _identity(db):
                    damage = "it is another registry"
        if damage:
            raise LibraryError("copy_failed", f"The copy of the registry is damaged: {damage}")
        (tmp / MANIFEST).write_text(json.dumps(manifest, indent=1))
        for path in (copy, tmp / MANIFEST, tmp):  # on the disk before the registry changes
            _fsync_path(path)
        yield final


def upgrade_registry(cfg: Config, expected: str, dest_root: Path) -> dict[str, Any]:
    """Give an existing registry the schema of this release, and keep a copy of it as it was
    (``registry_kept``). Offline: programs of the previous release cannot write any more. A failure
    changes nothing, and leaves the copy if there is one."""
    path = cfg.registry_file
    if unix_uid() != cfg.home.stat().st_uid:
        raise LibraryError("wrong_owner", f"Only the owner of {cfg.home} upgrades its registry")
    check_home(cfg.home)
    if not path.is_file():
        raise LibraryError("no_registry", f"{path} does not exist; a new library needs no upgrade")
    done: dict[str, Any] = {"registry": str(path), "library_id": expected}

    @contextlib.contextmanager
    def prepare(db: sqlite3.Connection) -> Iterator[None]:
        if (damage := db.execute("PRAGMA integrity_check(1)").fetchone()[0]) != "ok":
            raise LibraryError("damaged_registry", f"{path} is damaged: {damage}")
        if not (pending := pending_migrations(db)):
            raise LibraryError("invalid_state", f"{path} has the schema of this release already")
        if OWNERS in pending:
            require_current(db)  # says which upgrade it needs
        if (own := _read_library_id(db)) != expected:
            raise LibraryError("wrong_library", f"{path} is library {own}")
        _refuse_if_moved(db)
        _require_idle(db)
        done["from"] = db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
        done["to"] = max(pending)
        with registry_kept(db, dest_root) as copy:
            yield
        done["backup"] = str(copy)

    Registry(path, cfg.library.journal_mode, upgrade=prepare)
    return done


def _repoint_paths(registry_file: Path, home: Path) -> None:
    """Absolute artifact paths in the registry are informational; point them at ``home``."""
    with contextlib.closing(sqlite3.connect(registry_file)) as con:
        # A backup of an older release is upgraded after it has been restored.
        has_type = any(row[1] == "media_type" for row in con.execute("PRAGMA table_info(versions)"))
        type_column = "media_type" if has_type else "'application/pdf'"
        for vid, digest, media_type in con.execute(
            f"SELECT version_id, digest, {type_column} FROM versions WHERE digest IS NOT NULL"  # noqa: S608 -- fixed schema fragment
        ).fetchall():
            new = Archive(home).artifact_path(digest, media_type)
            con.execute("UPDATE versions SET path=? WHERE version_id=?", (str(new), vid))
        con.commit()


def private_stores(home: Path) -> list[str]:
    """What a backup leaves out."""
    return [
        name
        for name in ("foreground", "session-cache", "acquisition-v2")
        if os.path.lexists(home / name)
    ]


@contextlib.contextmanager
def _only_move(home: Path) -> Iterator[None]:
    """The mark of a move does not tell whether the command that set it still runs: this does."""
    with (home / MOVE_LOCK).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LibraryError("busy", "another relocate of this library is running") from None
        yield


def relocate(lib: Library, new_home: Path, *, cancel: bool = False) -> dict[str, Any]:
    """Move this library to an empty ``new_home`` (ADR 0011 D9). Each step is on the disk before the
    next begins, so that the registry here tells what an interrupted move has done.

    1. ``moving``: refuse while a worker holds a lease, a delivery host runs or an agent of a managed
       task is not accounted for, then mark the registry. From now on no process begins to write to
       it or to the acquisition ledger (``library_moved``); a write that has begun is finished and
       copied. Copy into a temporary sibling of ``new_home``: the registry through SQLite's backup
       API, the archive (each copied PDF checked against its digest), the metadata, the native text.
       Repoint the stored PDF paths and clear the marks in the copy. Last copy the ledger with its
       staged originals, and close it here under the same lock. A failure undoes all of it. The
       mark, the copy's temporary name, its registry and its ledger all carry an id of their own, so
       that no other directory passes for this copy.
    2. ``placing``: rename the copy into place, check it. A failure undoes nothing.
    3. ``moved``: the old home stays closed for good.

    Running it again with the same target undoes an interrupted ``moving`` and starts over, and
    finishes ``placing``. ``cancel`` gives up the first, and the second only while the copy is still
    under its temporary name. The config file is not edited and the old home is not deleted; the RAGFlow
    dataset stays where it is (the library id moves with the registry)."""
    old = lib.cfg.home.resolve()
    with _only_move(old):
        if cancel:
            return _cancel_move(lib, old)
        return _relocate(lib, old, new_home.expanduser().resolve())


def _scratch(lib: Library, new: Path) -> Path | None:
    """Where the copy of the move that the registry names is made."""
    move = _move_id(lib)
    return new.parent / f".{new.name}.relocating-{move}" if move else None


def _move_id(lib: Library) -> str | None:
    with lib.registry.read() as c:
        row = c.execute("SELECT value FROM library_meta WHERE key='move_id'").fetchone()
    return row and row[0]


def _is_there(path: Path) -> bool:
    """Any error but absence is one: it must not pass for a copy that was never made."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _stage(lib: Library, **marks: str | None) -> None:
    with lib.registry.write(allow_moving=True, durable=True) as c:
        for key, value in marks.items():
            if value is None:
                c.execute("DELETE FROM library_meta WHERE key=?", (key,))
            else:
                _set_meta(c, key, value)


def _undo_move(lib: Library, new: Path) -> None:
    """Open the old home again. The mark goes last."""
    if tmp := _scratch(lib, new):
        shutil.rmtree(tmp, ignore_errors=True)
    reopen_store(lib)
    _stage(lib, moving_to=None, move_id=None)


def _cancel_move(lib: Library, old: Path) -> dict[str, Any]:
    mark = lib.registry.relocation()
    if mark is None or mark["state"] == "moved":
        raise LibraryError("invalid_state", "no relocation of this library is in progress")
    target = Path(mark["target"])
    if mark["state"] == "placing":
        tmp = _scratch(lib, target)
        try:
            unplaced = bool(tmp and _copy_meta(lib, tmp, old)) and not (
                _is_there(target) and any(target.iterdir())
            )
        except (OSError, sqlite3.Error, LibraryError):
            unplaced = False
        if not unplaced:
            raise LibraryError(
                "invalid_state",
                f"the library is at {target} by now, or its disk is not mounted: run relocate "
                f"{target} again to finish the move. If that copy is damaged and nobody has used "
                f"it, rename it back to {tmp}, then cancel",
            )
        _stage(lib, move_stage=None)  # before the copy goes: a part of it must never be placed
    _undo_move(lib, target)
    return {"cancelled": mark["target"], "home": str(old)}


def _copy_meta(lib: Library, home: Path, old: Path) -> dict[str, str]:
    """The notes in the registry at ``home``. Refused unless the move of the mark made it."""
    with contextlib.closing(
        sqlite3.connect((home / "registry.sqlite3").as_uri() + "?mode=ro", uri=True)
    ) as con:
        meta = dict(con.execute("SELECT key, value FROM library_meta").fetchall())
    want = (lib.registry.library_id(), str(old), _move_id(lib))
    if (meta.get("library_id"), meta.get("relocated_from"), meta.get("move_id")) != want:
        raise LibraryError("invalid_state", f"{home} is not the copy that this move made")
    return meta


def _relocate(lib: Library, old: Path, new: Path) -> dict[str, Any]:
    reg = lib.registry
    if retired := [name for name in private_stores(old) if name not in MOVED]:
        raise LibraryError(
            "private_state", f"{old} holds stores of a retired release: {', '.join(retired)}"
        )
    mark = reg.relocation()
    if mark is not None and mark["state"] == "moved":
        raise LibraryError("library_moved", f"this library was already moved to {mark['target']}")
    if mark is not None and mark["target"] != str(new):
        raise LibraryError(
            "invalid_state",
            f"a move to {mark['target']} was interrupted: run relocate with that target again, "
            "or relocate --cancel",
        )
    if mark is not None and mark["state"] == "placing":
        return _place(lib, old, new, None)
    if new == old or new.is_relative_to(old) or old.is_relative_to(new):
        raise LibraryError("invalid_argument", f"{new} must lie outside the current home {old}")
    if new.exists():
        if not new.is_dir() or any(new.iterdir()):
            raise LibraryError("not_empty", f"{new} exists and is not empty")
        check_home(new)
    elif shared(old) and not new.parent.is_dir():
        raise LibraryError(
            "invalid_argument", f"create {new.parent} first, so that the whole team can reach it"
        )
    if mark is not None:
        _undo_move(lib, new)
    with hosts_stopped(lib):
        move = secrets.token_hex(8)
        with reg.write(allow_moving=True, durable=True) as r:
            if _relocation(r) is not None:  # another relocate marked it since we looked
                raise LibraryError(
                    "invalid_state",
                    "another relocation of this library started; run relocate again",
                )
            _require_idle(r)
            _set_meta(r, "moving_to", str(new))
            _set_meta(r, "move_id", move)
        try:
            tmp = new.parent / f".{new.name}.relocating-{move}"
            damaged = _copy_library(lib, old, new, tmp)
            with closing_store(lib, new) as c:
                if c:
                    copy_store(lib, tmp, move)
                _fsync_tree(tmp)
                _fsync_path(new.parent)
            _stage(lib, move_stage="placing")
        except BaseException:
            if reg.relocation() == {"state": "moving", "target": str(new)}:
                with contextlib.suppress(Exception):  # then a second run or --cancel does it
                    _undo_move(lib, new)
            raise
        return _place(lib, old, new, damaged)


def _place(lib: Library, old: Path, new: Path, damaged: list[str] | None) -> dict[str, Any]:
    """Put the finished copy into its place, unless an earlier run did, and retire the old home.
    ``damaged`` is None in a second run: what befell the copy since the first is unknown."""
    resumed = damaged is None
    try:
        move, tmp = _move_id(lib), _scratch(lib, new)
        if move is None or tmp is None:
            raise LibraryError("invalid_state", "the registry does not name the copy")
        if _is_there(tmp):
            _copy_meta(lib, tmp, old)
            if new.exists():
                new.rmdir()  # it was empty
            os.replace(tmp, new)
        _fsync_path(new.parent)
        meta = _copy_meta(lib, new, old)
        with contextlib.closing(
            sqlite3.connect((new / "registry.sqlite3").as_uri() + "?mode=ro", uri=True)
        ) as con:
            originals = _originals(con)
            archived = con.execute(
                "SELECT COUNT(DISTINCT digest) FROM versions WHERE digest IS NOT NULL"
            ).fetchone()[0]
        if damaged is None:
            damaged = _damaged_originals(_check_files(new, originals))
            if lost := sorted(
                {*damaged} - {*_damaged_originals(verify_archive(lib, only={*damaged}))}
            ):
                raise LibraryError(
                    "missing_original", f"copy these again from {old / 'archive'}: {lost[:3]}"
                )
        staged = check_store(lib, new, move) if "move_ledger" in meta else []
        out = _what_next(lib, old, new) | {
            "archived_pdfs": archived,
            "archive_damage_carried_over": damaged,
            "staged_damage_carried_over": staged,
            "resumed": resumed,
        }
        (old / MOVED_TO_FILE).write_text(f"{new}\n", encoding="utf-8")  # outlives the old registry
        _stage(lib, moved_to=str(new), moving_to=None, move_stage=None, move_id=None)
    except Exception as exc:
        raise LibraryError(
            "unfinished_move",
            f"the copy of the library is complete, but putting it at {new} did not finish ({exc}). "
            f"The old home stays closed: run relocate {new} again",
        ) from exc
    return out


def _damaged_originals(found: dict[str, Any]) -> list[str]:
    return sorted({*found["missing"], *found["corrupt"]})


def _copy_library(lib: Library, old: Path, new: Path, tmp: Path) -> list[str]:
    """Everything but the acquisition ledger, on the disk. Returns the damage that was there."""
    absent = [d for d in (new.parent, *new.parent.parents) if not d.exists()]
    new.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    for folder in absent:
        _fsync_path(folder.parent)
    tmp.mkdir(mode=0o700)
    _keep_team(tmp, old, new, old)
    # Damage already in the source is carried over and reported.
    damaged = _damaged_originals(verify_archive(lib))
    lib.registry.backup_to(tmp / "registry.sqlite3")
    for sub in ("archive", "metadata"):
        if (old / sub).is_dir():
            shutil.copytree(
                old / sub,
                tmp / sub,
                ignore=shutil.ignore_patterns(".capture-*", ".publish.lock"),
            )
    _copy_native(lib.cfg.native_dir, tmp / "native")
    with contextlib.closing(sqlite3.connect(tmp / "registry.sqlite3")) as con:
        after = _damaged_originals(_check_files(tmp, _originals(con)))
        if bad := sorted({*after} - {*damaged}):
            raise LibraryError(
                "copy_failed", f"{len(bad)} archived files differ after copying: {bad[:3]}"
            )
        con.execute("DELETE FROM library_meta WHERE key IN ('moving_to','moved_to','move_ledger')")
        _set_meta(con, "relocated_from", str(old))
        if has_store(lib):
            _set_meta(con, "move_ledger", "copied")
        con.commit()
    _repoint_paths(tmp / "registry.sqlite3", new)
    data_file(tmp / "registry.sqlite3", 0o600)  # open to the team, whoever opens it first
    _fsync_tree(tmp)  # once more with the ledger, but then under its lock and with little to do
    return damaged


def _fsync_tree(root: Path) -> None:
    def unreadable(exc: OSError) -> None:
        raise exc

    for folder, _, files in os.walk(root, onerror=unreadable):
        for path in (Path(folder), *(Path(folder, name) for name in files)):
            if not path.is_symlink():
                _fsync_path(path)


def _what_next(lib: Library, old: Path, new: Path) -> dict[str, Any]:
    """The report of a move: what is left to do, and what is left in the old home."""
    change, later, stay = [f"library.home: {new}"], [], set()
    before = [folder.expanduser().resolve() for folder in lib.cfg.library.import_dirs]
    for given in before:
        if any(given.is_relative_to(old / name) for name in COPIED):
            later.append(new / given.relative_to(old))
            change.append(f"library.import_dirs: {later[-1]} for {given}")
            continue
        later.append(given)
        if given.is_relative_to(old) and given != old:
            stay.add(given.relative_to(old).parts[0])
            change.append(f"library.import_dirs: {given} was not moved: keep it or move it")
    staging = "acquisition-v2/staging"
    if any((old / staging).is_relative_to(d) for d in before) and not any(
        (new / staging).is_relative_to(d) for d in later
    ):
        change.append(f"library.import_dirs: add {new / staging}")
    if lib.cfg.library.registry_path is not None:
        change.append(f"remove library.registry_path (the registry is now {new}/registry.sqlite3)")
    cfg_file = lib.cfg.config_file
    return {
        "moved_from": str(old),
        "moved_to": str(new),
        "library_id": lib.registry.library_id(),
        "left_in_old_home": sorted(
            p.name
            for p in old.iterdir()
            if p.name not in {*MOVED, "registry.sqlite3", MOVED_TO_FILE, MOVE_LOCK} - stay
        ),
        "config_file": str(cfg_file) if cfg_file else None,
        "config_change": change,
        "next": [
            (
                f"edit {cfg_file}: "
                if cfg_file
                else "edit /etc/anrl/config.yaml (or the config you select with --config or "
                "RESEARCH_LIBRARY_CONFIG everywhere): "
            )
            + "; ".join(change),
            "restart the worker, the delivery host and every agent session (their MCP servers) with "
            "that config; until then they can read but every write fails with library_moved",
            f"the RAGFlow dataset {lib.cfg.ragflow.primary_dataset!r} stays as it is",
            f"the old home {old} is kept; once the new one works, delete its "
            f"{', '.join(name for name in MOVED if name not in stay)} but keep registry.sqlite3 and "
            f"{MOVED_TO_FILE}: they turn away every process still configured for the old home (with "
            "them gone, such a process would start an empty library there)",
        ],
    }


def reindex(
    lib: Library,
    dataset: str | None = None,
    *,
    limit: int | None = None,
    retry_failed: bool = False,
) -> dict[str, Any]:
    """Rebuild the derived index from the archive. Idempotent and safe to repeat.

    ``limit`` bounds the *window*: the oldest N versions still missing from the index, counting
    those already queued or running (so repeating the call while a stage is in flight adds only as
    many as have finished). Versions whose artifact is missing/corrupt, and versions whose last
    index job failed deterministically (a PDF MinerU cannot read), are left out of the window
    instead of being re-parsed on every call; ``retry_failed`` puts the latter back.

    1. The registry's belief is checked against RAGFlow: a dataset or document that no longer
       exists is forgotten (``indexed`` rows are only a cache of what RAGFlow holds), so a wiped
       or restored-elsewhere RAGFlow is detected.
    2. Every archived, integrity-ok version lacking an *indexed* document gets an index job;
       a finished job (succeeded/permanently failed) is requeued rather than silently reused.
    Only the configured primary dataset is supported: another dataset would need its own
    embedding stack/fingerprint, and silently filling it with SPECTER3 vectors would mix spaces.
    """
    if not lib.cfg.ragflow.enabled:
        raise LibraryError("ragflow_unavailable", "Use native backfill with RAGFlow disabled")
    primary = lib.cfg.ragflow.primary_dataset
    dataset = dataset or primary
    if dataset != primary:
        raise LibraryError(
            "dataset_not_configured",
            f"only the primary dataset {primary!r} can be rebuilt; a secondary dataset needs its "
            "own embedding configuration (not implemented)",
        )
    reg = lib.registry
    report: dict[str, Any] = {"dataset": dataset, "remote_verified": False}
    snapshots = text_index.missing_versions(lib)
    text_check = verify_archive(lib, {r["digest"] for r in snapshots})
    damaged = {*text_check["missing"], *text_check["corrupt"]}
    rebuilt = 0
    for snapshot in snapshots:
        if limit is not None and rebuilt >= limit:
            break
        if snapshot["digest"] not in damaged:
            text_index.index_version(lib, snapshot["version_id"])
            rebuilt += 1
    report["text_rebuilt"] = rebuilt
    report["text_missing_or_corrupt"] = len(damaged)
    ds = reg.get_dataset(dataset)
    if ds is not None:
        try:
            rf = lib.ragflow()
            remote = rf.find_dataset(dataset)
            if remote is None or remote["id"] != ds["ragflow_id"]:
                report["dataset_lost"] = True
                reg.drop_dataset(dataset)  # ensure_dataset recreates it, with a fresh id
                report["stale_index_rows"] = "all"
            else:
                lost: list[int] = []
                for row in reg.index_documents_for_dataset(dataset):
                    if row["state"] != "indexed" or not row["ragflow_doc_id"]:
                        continue
                    doc = rf.get_document(ds["ragflow_id"], row["ragflow_doc_id"])
                    # document metadata lives in MySQL; the chunks live in the doc store.
                    # A rebuilt/lost Elasticsearch volume leaves the former intact.
                    if (
                        doc is None
                        or not doc.done
                        or doc.chunk_count <= 0
                        or not rf.list_chunks(ds["ragflow_id"], doc.id, page_size=1)[0]
                    ):
                        lost.append(row["id"])
                reg.drop_index_documents(lost)
                report["stale_index_rows"] = len(lost)
            report["remote_verified"] = True
        except RagflowError as e:
            raise LibraryError("ragflow_unavailable", str(e)) from e
    with reg.read() as c:
        cands = c.execute(
            "SELECT v.version_id, v.digest FROM versions v WHERE v.digest IS NOT NULL "
            "AND v.media_type='application/pdf' AND v.integrity = 'ok' AND NOT EXISTS (SELECT 1 FROM index_documents d "
            "WHERE d.version_id = v.version_id AND d.dataset_name = ? AND d.state = 'indexed') "
            "ORDER BY v.created_at, v.version_id",
            (dataset,),
        ).fetchall()
    ver = verify_archive(lib, {r["digest"] for r in cands})  # only what could be indexed
    bad = {*ver["missing"], *ver["corrupt"]}
    # an index job that no retry will fix stays out until ``--retry-failed``
    facts = index_facts(lib, [r["version_id"] for r in cands])
    window: list[dict[str, Any]] = []
    skipped = known_failures = 0
    for r in cands:
        if r["digest"] in bad:
            skipped += 1
            continue
        job = facts[r["version_id"]]
        if not retry_failed and job["stage"] == "failed" and not job["retryable"]:
            known_failures += 1
            continue
        window.append(job)
    candidates = len(window)
    if limit is not None:
        window = window[: max(limit - rebuilt, 0)]
    queued = requeued = active = in_flight = 0
    for job in window:
        vid, state = job["version_id"], job["job_state"]
        if state == "leased":
            active += 1  # a worker is on it right now; do not pull its rows from under it
            continue
        if state in ("queued", "retry_wait"):
            in_flight += 1  # already on its way: nothing to do, and no state to rewrite
            continue
        if state == "permanent_failure":
            # the guarded transition of `retry`: the job as it is now decides, in one transaction
            try:
                retry_job(lib, job["job_id"], known_failures=retry_failed)
                requeued += 1
            except LibraryError as e:
                if e.code == "known_failure":
                    known_failures += 1  # it failed again after the window was drawn
                elif e.code == "not_retryable":
                    in_flight += 1  # another caller or a worker has it by now
                else:
                    raise
            continue
        # no job, or one that succeeded before its index was lost. A document that failed to
        # parse restarts from "uploaded": reset the row BEFORE a job can be leased for it.
        reset = False
        for d in reg.index_documents_for_version(vid):
            if d["dataset_name"] == dataset and d["state"] == "parse_failed":
                reg.update_index_document(
                    d["id"],
                    state="uploaded",
                    error=None,
                    parse_started_at=None,
                    running_since=None,
                )
                reset = True
        if job["job_id"] is None:
            _, done = reg.enqueue_job(
                "index",
                f"index:{vid}:{dataset}",
                {"version_id": vid, "dataset": dataset},
            )
            queued += int(done)
        else:
            done = reg.requeue_job(job["job_id"], states=("succeeded",))
            requeued += int(done)
        if done:  # otherwise the job is someone else's by now, and so is the version's state
            reg.set_version_state(vid, VersionState.UPLOADED if reset else VersionState.ARCHIVED)
    report.update(
        candidates=candidates,
        window=len(window),
        newly_queued=queued,
        requeued=requeued,
        already_in_flight=in_flight,
        skipped_missing_or_corrupt=skipped,
        skipped_known_failures=known_failures,
        skipped_active_jobs=active,
    )
    return report
