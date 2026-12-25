"""Offline inventory and restore drill. No Library construction, network or grant replay."""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import tomllib
from contextlib import closing
from pathlib import Path

GENERATED = {
    "literature-search": "583f443ac15e92125dc4c630a8079de24ceb35327a3939fcf931d7ee98b5dcc6",
    "literature-scout": "f06b15a653aa5bb85aeb6afaf46cc66c27cc494e991c2c9984cbe4e28fafbe20",
    "paper-note": "d9cd73fb307e03fddc982ee7139bad457560e03df49d7cb56c745d652e83f106",
}


def registrations(relative: str, body: bytes) -> dict:
    """Compare names and profiles; never echo arbitrary commands, arguments or env values."""
    if relative not in {".claude.json", ".pi/agent/mcp.json", ".codex/config.toml"}:
        return {}
    split = relative.startswith(".pi/")
    base = "research-library"
    expected = {base: ["--profile", "core"] if split else []}
    if split:
        expected.update(
            {base + "-" + name: ["--profile", name] for name in ("research", "intake", "novelty")}
        )
    try:
        records = (
            tomllib.loads(body.decode()).get("mcp_servers", {})
            if relative.endswith("toml")
            else json.loads(body).get("mcpServers", {})
        )
        return dict(
            profiles={
                name: (
                    "absent"
                    if name not in records
                    else "match"
                    if records[name].get("args", []) == args
                    else "check"
                )
                for name, args in expected.items()
            },
            check_command=[
                name
                for name in expected
                if name in records
                and records[name].get("command")
                != str(
                    Path(os.environ.get("ANRL_BIN", Path.home() / ".local/bin"))
                    / "research-library-mcp"
                )
            ],
            config_overrides=[
                name
                for name in expected
                if name in records and "RESEARCH_LIBRARY_CONFIG" in records[name].get("env", {})
            ],
            unexpected=sum(key.startswith(base) and key not in expected for key in records),
        )
    except (TypeError, ValueError, AttributeError, RecursionError):
        return {"profiles": "unknown"}


def inventory(home: Path, roots: list[Path]) -> dict:
    agents = Path.home() / ".claude/agents"
    result = {}
    for name, expected in GENERATED.items():
        f = agents / (name + ".md")
        result[name] = (
            "unknown"
            if f.is_symlink()
            else "absent"
            if not f.is_file()
            else "quarantine_candidate"
            if hashlib.blake2b(f.read_bytes(), digest_size=32).hexdigest() == expected
            else "preserve"
        )
    stores = [home / name for name in ("foreground", "session-cache", "acquisition-v2")]
    counts = {}
    for root in roots + stores:
        if root.is_symlink() or not root.is_dir():
            counts[str(root)] = "unknown" if root in roots or os.path.lexists(root) else "absent"
            continue
        # Never infer completion from a snapshot or an empty manifest list.
        counts[str(root)] = {
            "entries": sum(1 for _ in root.iterdir()),
            "manual_reconciliation_required": True,
        }
    user = Path.home()
    hooks = {}
    for relative in (
        ".claude/settings.json",
        ".claude.json",
        ".codex/config.toml",
        ".pi/agent/mcp.json",
        ".pi/agent/APPEND_SYSTEM.md",
        ".codex/AGENTS.md",
        ".claude/CLAUDE.md",
    ):
        file = user / relative
        if not file.is_file() or file.stat().st_size > 16_000_000:
            hooks[relative] = "unknown" if os.path.lexists(file) else "absent"
            continue
        body = file.read_bytes()
        hooks[relative] = dict(
            **registrations(relative, body),
            references=body.count(b"research-library"),
            hooks=body.count(b"hooks"),
            policy_matches=(
                Path(__file__).resolve().parents[1] / "integrations/research-library.md"
            )
            .read_bytes()
            .strip()
            in body,
        )
    links = {
        str(p.relative_to(user)): str(p.resolve())
        if p.is_symlink()
        else "copy of " + (p / ".anrl-revision").read_text().strip()
        if (p / ".anrl-revision").is_file()
        else "unmanaged"
        if p.exists()
        else "absent"
        for client in (".claude", ".agents", ".pi/agent")
        for skill in (
            "deep-research",
            "novelty-check",
            "ordinary-research-survey",
            "research-prefill",
        )
        for p in [user / client / "skills" / skill]
    }
    return dict(
        review_before_switch=hooks,
        skills=links,
        definitions=result,
        roots=counts,
        manual_roots_declared=bool(roots),
        release=str((Path(os.environ["ANRL_ROOT"]) / "current").resolve())
        if "ANRL_ROOT" in os.environ
        else None,
    )


def drill(home: Path, dest: Path) -> dict:
    """Requires quiesced, self-contained source. Use only on an offline copy."""
    if home.is_symlink() or not home.is_dir():
        raise ValueError("unsafe source")
    if dest.resolve().is_relative_to(home.resolve()):
        raise ValueError("nested destination")
    dest.mkdir(mode=0o700)
    for p in home.rglob("*"):
        if p.is_symlink() or not (p.is_dir() or p.is_file()):
            raise ValueError("unsafe tree")
    snap = dest / "snapshot"
    shutil.copytree(home, snap)
    restored = dest / "offline"
    shutil.copytree(snap, restored)
    checked = 0
    for p in home.rglob("*"):
        if not p.is_file():
            continue
        f = restored / p.relative_to(home)
        with p.open("rb") as a, f.open("rb") as b:
            if (
                hashlib.file_digest(a, "blake2b").digest()
                != hashlib.file_digest(b, "blake2b").digest()
            ):
                raise ValueError("copy mismatch")
            checked += 1
    databases = 0
    for f in restored.rglob("*"):
        if f.is_file() and f.suffix in (".sqlite", ".sqlite3", ".db"):
            with closing(sqlite3.connect(f.as_uri() + "?mode=ro", uri=True)) as c:
                if c.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("database mismatch")
                databases += 1
    return dict(files=checked, databases=databases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("home", type=Path)
    parser.add_argument("--root", type=Path, action="append", default=[])
    parser.add_argument("--offline-drill", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            drill(args.home, args.offline_drill.resolve())
            if args.offline_drill
            else inventory(args.home, args.root)
        )
    )
