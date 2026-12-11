"""Configuration: YAML file + environment, secrets only from the environment.

Search order for the config file: ``--config``, ``$RESEARCH_LIBRARY_CONFIG``,
``~/.config/research-library/config.yaml`` (never the current directory). A library *is* its config
file: ``library.home`` (registry, archive, metadata, logs) and ``ragflow.primary_dataset`` (its
index) are chosen together there, and nothing else moves the home (ADR 0011 D9). Secrets (API keys)
are never read from YAML:
the YAML holds the *name* of the environment variable (``api_key_env``). A secrets env-file
(``~/.config/research-library/secrets.env``, mode 0600) is loaded into the process
environment without overriding variables that are already set.
"""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

DEFAULT_HOME = Path("~/.local/share/research-library")
DEFAULT_SECRETS = Path("~/.config/research-library/secrets.env")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LibraryConfig(_Model):
    home: Path = DEFAULT_HOME
    max_pdf_bytes: int = 64 * 1024 * 1024
    # Quotas protect the owner's disk and the upstream providers from a runaway agent. 0 disables.
    # Archive: no new PDF is stored once the archive (distinct files) would exceed this size.
    max_archive_bytes: int = 20 * 1024**3
    # Fetch rate: at most this many *new* fetch jobs may be created per rolling hour (repeats of
    # an existing request are free: they map to the existing job).
    max_new_fetches_per_hour: int = 200
    max_attempts: int = 5
    # How long a worker owns a job before another worker may take it over (crash recovery).
    lease_seconds: float = 120.0
    # Hosts that may be fetched when an agent supplies a URL (plus *.suffix entries).
    approved_hosts: list[str] = Field(
        default_factory=lambda: [
            "arxiv.org",
            "export.arxiv.org",
            "openreview.net",
            "aclanthology.org",
            "proceedings.mlr.press",
            "papers.nips.cc",
            "proceedings.neurips.cc",
            "*.biorxiv.org",
            "*.medrxiv.org",
        ]
    )
    # Directories from which explicit local PDF imports are allowed.
    import_dirs: list[Path] = Field(default_factory=list)
    # Identifying contact for provider User-Agents. Public identifiers only.
    contact: str | None = None
    # Credentials and paper text go to ragflow.base_url / embedding.base_url. Refuse anything
    # but loopback unless the owner explicitly opts in (e.g. a reviewed internal host).
    allow_remote_services: bool = False
    # A finished-but-failed fetch is retried when someone asks again after this long (so one
    # throttled provider cannot freeze a paper forever); metadata-only results are re-checked
    # for a newly available open-access copy after the second interval.
    refetch_failed_after_s: float = 600.0
    refetch_metadata_only_after_s: float = 86400.0
    # Dependency outages (embedding/RAGFlow down or restarting, a paused OpenAlex during a DOI
    # fetch) do not count as the paper's fault: they are counted apart from `max_attempts` and
    # retried with capped exponential backoff (<= 10 min) for this many outages (~6 h at the cap)
    # before the job is parked as permanent_failure.
    outage_max_attempts: int = 40
    # Upper bound for --wait / MCP wait_timeout_s.
    max_wait_seconds: float = 300.0
    # Ask arXiv (OAI-PMH, one extra request) for the date of every version of a fetched paper.
    # Failure is never fatal: the version dates stay unknown.
    arxiv_version_dates: bool = True
    # Registry journal mode. "auto": WAL on local filesystems, DELETE on network ones (NFS).
    journal_mode: str = "auto"
    # Where registry.sqlite3 lives; default <home>/registry.sqlite3.
    registry_path: Path | None = None


class RagflowConfig(_Model):
    base_url: str = "http://127.0.0.1:19380"
    api_key_env: str = "RAGFLOW_API_KEY"
    primary_dataset: str = "papers-passages-specter3-v1"
    # Provider reference used when creating a dataset: model@instance@provider.
    embedding_model_ref: str = "allenai/specter3-base@specter3@OpenAI-API-Compatible"
    chunk_token_size: int = 768
    overlapped_percent: int = 10
    parse_method: str = "MinerU"  # pdf.parse_method in the RAGFlow ingestion pipeline
    request_timeout_s: float = 60.0
    # Upper bound on how long one document may be *actively parsed* (counted from the first time
    # the parser reports it RUNNING) before we give up.
    max_parse_seconds: int = 3600
    # A document that has not started parsing waits its turn (the parser handles one at a time).
    # After this long it is failed only if the parser is demonstrably idle: no document of this
    # library started or finished parsing in that time (parser events, not our own verdicts) and
    # RAGFlow reports no document RUNNING in any dataset. A dead task executor, not a long batch.
    max_queue_stall_seconds: int = 5400
    # Hard per-document bound on waiting for the parser to take a document at all (a lost task never
    # starts, however busy the queue). Stage big archives (`reindex --limit`) so the tail of a
    # batch does not wait this long: 24 h is about 1,700 papers at the measured 45-50 s each.
    max_queue_wait_seconds: int = 86400
    poll_interval_s: int = 10


class EmbeddingServiceConfig(_Model):
    # Host-side loopback port published by the compose `embedding` service. Used by doctor
    # and the fingerprint check; RAGFlow itself reaches it inside the compose network.
    base_url: str = "http://127.0.0.1:8610"
    api_key_env: str = "EMBED_API_KEY"
    model_id: str = "allenai/specter3-base"
    revision: str = "6bacee4d34e870d3ea41680d2e176f46d844e5d4"
    dimension: int = 1024
    timeout_s: float = 30.0


class ParserConfig(_Model):
    primary: str = "mineru"
    mineru_tier: str = "basic"  # declared; MinerU is not reachable from the host to verify


class AgentsConfig(_Model):
    """Models of the *subagents the host runs for the library* (the library itself calls no LLM).

    ``search_model`` drives the novelty-check search subagents and the paper-note subagent alike.
    An alias (``haiku``, ``sonnet``, ``opus``, ``fable``) works per invocation in Claude Code; a
    full model id works only through the rendered subagent definition (``install-agents``).
    """

    search_model: str = "haiku"
    search_effort: str = "medium"  # low | medium | high | xhigh | max, where the model supports it
    notes_enabled: bool = True  # False: fetch receipts carry no note_request
    max_parallel_search: int = Field(3, ge=1, le=8)  # novelty-check search subagents at once

    @model_validator(mode="after")
    def _plain_values(self) -> AgentsConfig:
        import re

        for name in ("search_model", "search_effort"):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:\-]{0,63}", getattr(self, name)):
                raise ValueError(f"agents.{name} must be a plain model alias/id or effort word")
        return self


PROVIDERS = ("arxiv", "openalex", "semantic_scholar", "crossref", "openreview", "unpaywall")


class SearchConfig(_Model):
    default_sources: list[str] = Field(
        default_factory=lambda: ["arxiv", "openalex", "semantic_scholar"]
    )
    max_results_per_source: int = 30
    cache_discoveries: bool = True
    # httpx timeout (per phase) of each request an agent-facing provider call makes; with
    # service.SEARCH_WAIT_S it also sets when such a call is cut off
    per_source_timeout_s: float = 20.0
    # Seconds between the starts of two requests to a provider, shared by every library process of
    # this user (ADR 0011 D10). Only the providers named here change; the others keep their
    # defaults (semantic_scholar 1.1 for its 1 request/s per key, arxiv 3.0, openalex 0.25,
    # crossref 0.2, openreview 0.3, unpaywall 0.2).
    min_interval_s: dict[str, float] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _known_intervals(self) -> SearchConfig:
        for name, value in self.min_interval_s.items():
            if name not in PROVIDERS:
                raise ValueError(f"search.min_interval_s: unknown provider {name!r}")
            if not 0 <= value <= 60:
                raise ValueError(f"search.min_interval_s.{name} must be between 0 and 60 seconds")
        return self


def _is_loopback_host(host: str) -> bool:
    """``localhost`` or a literal loopback IP; DNS names (even ``127.evil.example``) never count."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class Config(_Model):
    library: LibraryConfig = Field(default_factory=LibraryConfig)
    ragflow: RagflowConfig = Field(default_factory=RagflowConfig)
    embedding: EmbeddingServiceConfig = Field(default_factory=EmbeddingServiceConfig)
    parser: ParserConfig = Field(default_factory=ParserConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    agents: AgentsConfig = Field(default_factory=AgentsConfig)
    _source: Path | None = PrivateAttr(default=None)

    @property
    def config_file(self) -> Path | None:
        """The file this configuration was read from (None: built-in defaults only)."""
        return self._source

    @model_validator(mode="after")
    def _services_must_be_loopback(self) -> Config:
        if self.library.allow_remote_services:
            return self
        for name, url in (
            ("ragflow.base_url", self.ragflow.base_url),
            ("embedding.base_url", self.embedding.base_url),
        ):
            host = (urlparse(url).hostname or "").lower()
            if not _is_loopback_host(host):
                raise ValueError(
                    f"{name}={url!r} is not loopback; set library.allow_remote_services: true "
                    "only if you trust that host with the API key and paper text"
                )
        return self

    # -- derived paths -------------------------------------------------------
    @property
    def home(self) -> Path:
        return self.library.home.expanduser()

    @property
    def registry_file(self) -> Path:
        return (self.library.registry_path or self.home / "registry.sqlite3").expanduser()

    @property
    def archive_dir(self) -> Path:
        return self.home / "archive"

    @property
    def metadata_dir(self) -> Path:
        return self.home / "metadata"

    @property
    def exports_dir(self) -> Path:
        return self.home / "exports"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def tmp_dir(self) -> Path:
        return self.home / "tmp"

    def secret(self, env_name: str) -> str | None:
        return os.environ.get(env_name) or None


def load_env_file(path: Path) -> None:
    """Load KEY=VALUE lines into ``os.environ`` without overriding existing variables."""
    path = path.expanduser()
    if not path.is_file():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip("'\"")
        if key and key not in os.environ:
            os.environ[key] = value


def find_config_file() -> Path | None:
    """``$RESEARCH_LIBRARY_CONFIG`` or ``~/.config/research-library/config.yaml`` (no cwd lookup)."""
    explicit = os.environ.get("RESEARCH_LIBRARY_CONFIG")
    if explicit:
        p = Path(explicit).expanduser()
        if not p.is_file():
            raise FileNotFoundError(f"RESEARCH_LIBRARY_CONFIG={explicit} does not exist")
        return p
    # Deliberately NOT ``./config.yaml``: stdio MCP servers and hooks run in whatever project
    # directory the agent is in, and an unrelated (or hostile) config.yaml there must never be
    # able to redirect credentials/queries or break every tool.
    candidate = Path("~/.config/research-library/config.yaml").expanduser()
    return candidate if candidate.is_file() else None


def load_config(path: Path | None = None) -> Config:
    load_env_file(Path(os.environ.get("RESEARCH_LIBRARY_SECRETS", DEFAULT_SECRETS)))
    path = path or find_config_file()
    data: dict = {}
    if path is not None:
        data = yaml.safe_load(path.read_text()) or {}
    cfg = Config.model_validate(data)
    cfg._source = path.expanduser().resolve() if path is not None else None
    return cfg
