"""Offline diagnostic / explicit staging. Never loads a library or edits active settings."""

import argparse
import json
import os
import stat
from pathlib import Path

import yaml
from pydantic import ValidationError

from agent_native_research_library.config import Config
from agent_native_research_library.settings import Grants, Research, parse


def private(path: Path) -> dict:
    if path.is_symlink() or not path.is_absolute() or path.resolve() != path:
        raise ValueError("use the pinned absolute target")
    for d in path.parents:
        s = d.stat()
        if s.st_uid not in {0, os.getuid()} or (
            s.st_mode & 0o022 and not (s.st_uid == 0 and s.st_mode & stat.S_ISVTX)
        ):
            raise ValueError("unsafe parent")
    with os.fdopen(os.open(path, os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK), "rb") as f:
        s = os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
            raise ValueError("unsafe file")
        return parse(f.read(65537))


def stage(
    config: Path,
    research: Path | None = None,
    grants: Path | None = None,
    output: Path | None = None,
    approve: tuple[str, ...] = (),
) -> dict:
    data = private(config)
    try:
        before = Config.model_validate(data)
    except ValidationError as e:
        return {"blocked_paths": [".".join(map(str, x["loc"])) for x in e.errors()]}
    candidates = {}
    ignored = []
    if research:
        raw = private(research)
        if (
            set(raw) != {"acquisition"}
            or not isinstance(raw["acquisition"], dict)
            or raw["acquisition"].pop("version", None) != 2
        ):
            raise ValueError("unknown research schema")
        candidates["research"] = Research.model_validate(raw["acquisition"]).model_dump()
    if grants:
        raw = private(grants)
        if "foreground" in raw:
            ignored.append("foreground")
            raw.pop("foreground")
        candidates["grants"] = Grants.model_validate(raw).model_dump()
    conflicts = [k for k, v in candidates.items() if k in data and data[k] != v]
    if not set(approve) <= candidates.keys():
        raise ValueError("missing candidate")
    after = Config.model_validate(data | {k: candidates[k] for k in approve})

    def rights(c):
        return dict(
            scout=c.agents.scout.max_parallel,
            workflows=sorted(c.research.workflows) if c.research else [],
            grants=[k for k in ("drafts", "working", "cache") if c.grants and getattr(c.grants, k)],
        )

    if output:
        if (
            not approve
            or conflicts
            or output.name in {"config.yaml", "autonomy.json", "acquisition-v2.yaml"}
            or not output.is_absolute()
            or output.resolve() != output
            or output.parent.stat().st_uid != os.getuid()
            or output.parent.stat().st_mode & 0o077
        ):
            raise ValueError("unsafe staging or conflict")
        body = yaml.safe_dump(data | {k: candidates[k] for k in approve}).encode()
        if Config.model_validate(parse(body)) != after:
            raise ValueError("roundtrip")
        with os.fdopen(os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
    return dict(
        candidates={k: sorted(v) for k, v in candidates.items()},
        ignored=ignored,
        conflicts=conflicts,
        before=rights(before),
        after=rights(after),
        staged=bool(output),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("config", type=Path)
    for k in ("research", "grants", "output"):
        p.add_argument("--" + k, type=Path)
    p.add_argument("--approve", action="append", choices=["grants", "research"], default=[])
    try:
        result = stage(**vars(p.parse_args()))
    except (OSError, TypeError, ValueError, RuntimeError, yaml.YAMLError):
        p.error("Unsafe, incompatible, conflicting or duplicate settings; no activation")
    print(json.dumps(result))
    if result.get("blocked_paths") or result.get("conflicts"):
        raise SystemExit(1)
