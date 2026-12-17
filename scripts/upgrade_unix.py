"""Offline, backed-up single-author libraries only. Never start clients after a failed upgrade."""

import argparse
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path

from agent_native_research_library.config import Config, load_config
from agent_native_research_library.library import unix_uid
from agent_native_research_library.registry import Registry


def upgrade(cfg: Config, expected: str, previous_uid: int) -> None:
    if unix_uid() != cfg.home.stat().st_uid:
        raise PermissionError("Only the library operator can migrate")
    if not 0 <= previous_uid < 2**32 - 1:
        raise ValueError("Invalid previous UID")
    path = cfg.registry_file
    with ExitStack() as stack:

        def open_existing(db: Path) -> sqlite3.Connection:
            c = stack.enter_context(closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True)))
            if (
                c.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                or c.execute("PRAGMA foreign_key_check").fetchone()
            ):
                raise ValueError("Damaged database")
            return c

        registry = open_existing(path)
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
        root = cfg.home / "acquisition-v2"
        ledger = open_existing(root / "ledger.sqlite") if root.exists() else None
        if ledger is not None:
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
        Registry(path, cfg.library.journal_mode, previous_uid=previous_uid)
        if ledger is not None:
            ledger.commit()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("library_id")
    parser.add_argument("--previous-uid", required=True, type=int)
    args = parser.parse_args()
    upgrade(load_config(args.config), args.library_id, args.previous_uid)
