"""Read the independent operator policy on each authorization boundary."""

import os
import stat
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import Field

from ..autonomy import Strict, digest, require
from ..config import AgentsConfig, load_config
from ..errors import LibraryError
from ..library import Library

Profile = Literal[
    "ordinary-research-survey",
    "deep-research",
    "novelty-check.standard",
    "novelty-check.rigorous",
    "research-prefill",
]
Name = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^\S+$")]


class Target(Strict):
    min_papers: int = Field(ge=0)


class Policy(Strict):
    version: Literal[2]
    library_id: Name
    projects: list[Name] = Field(min_length=1)
    providers: list[Name]
    token_budget: int = Field(gt=0)
    workflows: dict[Profile, Target] = Field(min_length=1)


class Settings(Strict):
    acquisition: Policy


class Unique(yaml.SafeLoader):
    def construct_mapping(self, node: Any, deep: bool = False) -> dict[Any, Any]:
        value = super().construct_mapping(node, deep)
        require(len(value) == len(node.value), "duplicate_key")
        return value


def root(lib: Library) -> Path:
    return lib.cfg.home.resolve() / "acquisition-v2"


def read(lib: Library) -> tuple[Policy, AgentsConfig]:
    path = Path.home() / ".config/research-library/acquisition-v2.yaml"
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
            s = os.fstat(f.fileno())
            require(
                stat.S_ISREG(s.st_mode) and s.st_uid == os.getuid() and not s.st_mode & 0o077,
                "unsafe_policy",
            )
            data = f.read(65537)
    except FileNotFoundError as exc:
        raise LibraryError("absent", "No v2 policy") from exc
    except OSError as exc:
        raise LibraryError("invalid_policy", "Cannot open v2 policy") from exc
    try:
        require(
            len(data) <= 65536
            and not any(
                isinstance(t, (yaml.AliasToken, yaml.AnchorToken)) for t in yaml.scan(data)
            ),
            "invalid_policy",
        )
        p = Settings.model_validate(yaml.load(data, Loader=Unique)).acquisition  # noqa: S506 - SafeLoader subclass
        require(p.library_id == lib.registry.library_id(), "wrong_library")
        agents = load_config(lib.cfg.config_file).agents if lib.cfg.config_file else lib.cfg.agents
        require("max_parallel" in agents.scout.model_fields_set, "explicit_parallel_required")
        return p, agents
    except (OSError, ValueError, yaml.YAMLError, RecursionError, TypeError) as exc:
        raise LibraryError("invalid_policy", "Invalid acquisition or model configuration") from exc


def capabilities(lib: Library) -> dict[str, Any]:
    try:
        p, a = read(lib)
    except LibraryError as exc:
        return {"state": exc.code}
    return dict(
        state="configured",
        schema=2,
        providers=p.providers,
        implemented_providers=["arxiv"],
        installation_limits=dict(
            max_pdf_bytes=lib.cfg.library.max_pdf_bytes,
            max_archive_bytes=lib.cfg.library.max_archive_bytes,
        ),
        policy_source="owner acquisition-v2.yaml",
        installed=(root(lib) / "ledger.sqlite").is_file(),
        limit_scope="host_task",
        token_budget=p.token_budget,
        budget_mode="soft",
        meter="host-reported",
        workflows={k: v.min_papers for k, v in p.workflows.items()},
        agents=a.model_dump(),
        revision=digest([p.model_dump(), a.model_dump()]),
        staging_approved=any(
            (root(lib) / "staging").is_relative_to(x.expanduser().resolve())
            for x in lib.cfg.library.import_dirs
        ),
    )
