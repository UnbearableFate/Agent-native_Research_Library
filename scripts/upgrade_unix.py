"""Offline, backed-up single-author libraries only. Never start clients after a failed upgrade."""

import argparse
import sqlite3
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from agent_native_research_library.config import Config, load_config
from agent_native_research_library.library import unix_uid
from agent_native_research_library.maintenance import registry_kept
from agent_native_research_library.registry import Registry
from agent_native_research_library.storage import check_home


def upgrade(cfg: Config, expected: str, previous_uid: int, backups: Path) -> None:
    if unix_uid() != cfg.home.stat().st_uid:
        raise PermissionError("Only the library operator can migrate")
    if not 0 <= previous_uid < 2**32 - 1:
        raise ValueError("Invalid previous UID")
    check_home(cfg.home)

    def undamaged(c: sqlite3.Connection) -> None:
        if (
            c.execute("PRAGMA integrity_check(1)").fetchone()[0] != "ok"
            or c.execute("PRAGMA foreign_key_check").fetchone()
        ):
            raise ValueError("Damaged database")

    @contextmanager
    def prepare(registry: sqlite3.Connection) -> Iterator[None]:
        undamaged(registry)
        meta = dict(registry.execute("SELECT key,value FROM library_meta"))
        if meta.get("library_id") != expected or {"moving_to", "moved_to"} & meta.keys():
            raise ValueError("Wrong or relocated library")
        if registry.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] not in (
            15,
            16,
        ):
            raise ValueError("Expected a single-author registry at version 15 or 16")
        if registry.execute("SELECT 1 FROM jobs WHERE state='leased'").fetchone():
            raise ValueError("Resolve active leases before migration")
        with registry_kept(registry, backups):
            yield

    with ExitStack() as stack:
        root = cfg.home / "acquisition-v2"
        ledger = None
        if root.exists():
            file = (root / "ledger.sqlite").absolute().as_uri() + "?mode=rw"
            ledger = stack.enter_context(closing(sqlite3.connect(file, uri=True)))
            undamaged(ledger)
            ledger.execute("BEGIN IMMEDIATE")
            if ledger.execute("SELECT library,format FROM installation").fetchall() != [
                (expected, 2)
            ]:
                raise ValueError("Wrong acquisition installation")
            if ledger.execute("SELECT 1 FROM grants WHERE ended=0").fetchone():
                raise ValueError("Resolve active grants before migration")
            ledger.execute(
                "CREATE TABLE upgraded_accounts(id TEXT PRIMARY KEY,owner_uid INTEGER NOT NULL,closed TEXT,spent INTEGER DEFAULT 0,estimated INTEGER DEFAULT 0)"
            )
            ledger.execute(
                "INSERT INTO upgraded_accounts SELECT id,?,closed,spent,estimated FROM accounts",
                (previous_uid,),
            )
            ledger.execute("DROP TABLE accounts")
            ledger.execute("ALTER TABLE upgraded_accounts RENAME TO accounts")
            ledger.execute("UPDATE installation SET format=3")
        Registry(
            cfg.registry_file,
            cfg.library.journal_mode,
            upgrade=prepare,
            previous_uid=previous_uid,
        )
        if ledger is not None:
            ledger.commit()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("library_id")
    parser.add_argument("--previous-uid", required=True, type=int)
    parser.add_argument(
        "--backup",
        required=True,
        type=Path,
        help="directory for a copy of the registry as it was; it gets a folder named by the time",
    )
    args = parser.parse_args()
    upgrade(load_config(args.config), args.library_id, args.previous_uid, args.backup)
