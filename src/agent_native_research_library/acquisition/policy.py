"""Fresh operator policy. Installation and task authority are distinct."""

from pathlib import Path
from typing import Any

from .. import BUILD, PROTOCOL
from ..authority import snapshot
from ..autonomy import digest, require
from ..config import AgentsConfig, Config
from ..errors import LibraryError
from ..library import Library
from ..settings import Name as Name
from ..settings import Profile as Profile
from ..settings import Research as Policy


def root(lib: Library) -> Path:
    return lib.cfg.home.resolve() / "acquisition-v2"


def _check(lib: Library, cfg: Config) -> tuple[Policy, AgentsConfig]:
    require("research" not in cfg._invalid_domains, "invalid_policy")
    p = cfg.research
    if not p:
        raise LibraryError("absent", "No research grant")
    require(p.library_id == lib.registry.library_id(), "wrong_library")
    require(cfg.agents.scout.max_parallel > 0, "explicit_parallel_required")
    return p, cfg.agents


def read(lib: Library) -> tuple[Policy, AgentsConfig]:
    return _check(lib, snapshot(lib.cfg))


def capabilities(lib: Library, settings: Config | LibraryError | None = None) -> dict[str, Any]:
    result: dict[str, Any] = dict(
        build=BUILD,
        protocol=PROTOCOL,
        installed=(root(lib) / "ledger.sqlite").is_file(),
        authorized=False,
        host_connected=False,
        operational=False,
        limit_scope="host_task",
    )
    try:
        if isinstance(settings, LibraryError):
            raise settings
        cfg = settings or snapshot(lib.cfg)
        result["agents"] = cfg.agents.model_dump()
        p, a = _check(lib, cfg)
    except LibraryError as exc:
        return result | dict(state=exc.code)
    return result | dict(
        state="configured",
        schema=2,
        providers=p.providers,
        implemented_providers=["arxiv"],
        trusted_delivery=["doi"],
        installation_limits=dict(
            max_pdf_bytes=lib.cfg.library.max_pdf_bytes,
            max_archive_bytes=lib.cfg.library.max_archive_bytes,
        ),
        policy_source="config.yaml",
        token_budget=p.token_budget,
        budget_mode="soft",
        meter="host-reported",
        workflows={k: v.min_papers for k, v in p.workflows.items()},
        revision=digest([p.model_dump(), a.model_dump()]),
        staging_approved=any(
            (root(lib) / "staging").is_relative_to(x.expanduser().resolve())
            for x in lib.cfg.library.import_dirs
        ),
    )
