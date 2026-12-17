"""Authority is rooted at the owner's standard file, never a CLI or env override."""

import os
import stat
from pathlib import Path

import yaml

from .config import Config
from .errors import LibraryError
from .settings import parse


def snapshot(cfg: Config) -> Config:
    fixed = Path.home() / ".config/research-library/config.yaml"
    try:
        target = fixed.resolve(strict=True)
        if target != cfg.config_file:
            raise LibraryError("unsafe_policy", "Unpinned settings file")
        for parent in {*fixed.parents, *target.parents}:
            info = parent.stat()
            if info.st_uid not in (0, os.getuid()) or (
                info.st_mode & 0o022 and not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX)
            ):
                raise LibraryError("unsafe_policy", "Unsafe settings directory")
        with os.fdopen(os.open(target, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
            s = os.fstat(f.fileno())
            if (
                not stat.S_ISREG(s.st_mode)
                or s.st_uid != os.getuid()
                or s.st_mode & 0o077
                or not os.path.samestat(s, fixed.stat())
            ):
                raise LibraryError("unsafe_policy", "Unsafe settings")
            fresh = Config.model_validate(parse(f.read(65537)))
        if fresh.library != cfg.library:
            raise LibraryError("restart_required", "Library settings changed")
        return fresh
    except FileNotFoundError as exc:
        raise LibraryError("absent", "Missing settings") from exc
    except (OSError, ValueError, TypeError, RecursionError, RuntimeError, yaml.YAMLError) as exc:
        raise LibraryError("invalid_policy", "Cannot validate settings") from exc
