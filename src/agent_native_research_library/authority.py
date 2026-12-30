"""Recheck the pinned host file and the caller's private research settings on use."""

import os
import stat
from functools import lru_cache
from pathlib import Path

import yaml

from .config import Config, personal_file
from .errors import LibraryError
from .settings import parse

# the checks of the files are due on each use, the parsing only of new contents
_parsed = lru_cache(maxsize=4)(parse)


def _read(path: Path, *, personal: bool) -> dict:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
        s = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(s.st_mode)
            or s.st_mode & (0o077 if personal else 0o022)
            or (personal and s.st_uid != os.getuid())
            or not os.path.samestat(s, path.stat())
        ):
            raise LibraryError("unsafe_policy", "Unsafe settings")
        for parent in path.parents:
            info = parent.lstat()
            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid not in (0, s.st_uid)
                or (info.st_mode & 0o022 and not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX))
            ):
                raise LibraryError("unsafe_policy", "Unsafe settings directory")
        return _parsed(f.read(65537))


def snapshot(cfg: Config) -> Config:
    try:
        if cfg.config_file is None:
            raise LibraryError("absent", "Missing library configuration")
        host = _read(cfg.config_file, personal=False)
        user = _read(personal_file(), personal=True)
        fresh = Config.runtime(host, user)
        if fresh.model_dump(exclude={"research", "agents"}) != cfg.model_dump(
            exclude={"research", "agents"}
        ):
            raise LibraryError("restart_required", "Library settings changed")
        return fresh
    except FileNotFoundError as exc:
        raise LibraryError("absent", "Missing settings") from exc
    except (OSError, ValueError, TypeError, RecursionError, RuntimeError, yaml.YAMLError) as exc:
        raise LibraryError("invalid_policy", "Cannot validate settings") from exc
