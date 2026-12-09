"""Configuration: YAML file + environment, secrets only from the environment.

Search order for the config file: ``$RESEARCH_LIBRARY_CONFIG``, ``./config.yaml``,
``~/.config/research-library/config.yaml``. Secrets (API keys) are never read from YAML:
the YAML holds the *name* of the environment variable (``api_key_env``). A secrets env-file
(``~/.config/research-library/secrets.env``, mode 0600) is loaded into the process
environment without overriding variables that are already set.
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

DEFAULT_HOME = Path("~/.local/share/research-library")
DEFAULT_SECRETS = Path("~/.config/research-library/secrets.env")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LibraryConfig(_Model):
    home: Path = DEFAULT_HOME
    max_pdf_bytes: int = 64 * 1024 * 1024
    max_fetch_concurrency: int = 2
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
    # Registry journal mode. "auto": WAL on local filesystems, DELETE on network ones (NFS).
    journal_mode: str = "auto"
    # Where registry.sqlite3 lives; default <home>/registry.sqlite3.
    registry_path: Path | None = None


class RagflowConfig(_Model):
    base_url: str = "http://127.0.0.1:19380"
    api_key_env: str = "RAGFLOW_API_KEY"
    primary_dataset: str = "papers-passages-specter3-v1"
    fallback_dataset: str = "papers-passages-qwen3-v1"
    # Provider reference used when creating a dataset: model@instance@provider.
    embedding_model_ref: str = "allenai/specter3-base@specter3@OpenAI-API-Compatible"
    chunk_token_size: int = 768
    overlapped_percent: int = 10
    parse_method: str = "MinerU"  # pdf.parse_method in the RAGFlow ingestion pipeline
    request_timeout_s: float = 60.0
    # Upper bound on how long one document may stay in parsing before we give up.
    max_parse_seconds: int = 3600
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


class MineruServiceConfig(_Model):
    # Only used by `doctor`; RAGFlow reaches MinerU via its own provider registration.
    base_url: str = "http://127.0.0.1:8000"
    api_key_env: str = "MINERU_API_KEY"
    enabled_check: bool = False  # not published on the host by default


class ParserConfig(_Model):
    primary: str = "mineru"
    mineru_tier: str = "basic"  # declared; MinerU is not reachable from the host to verify
    fallback: str = "deepdoc"
    allow_fallback: bool = False


class SearchConfig(_Model):
    default_sources: list[str] = Field(
        default_factory=lambda: ["arxiv", "openalex", "semantic_scholar"]
    )
    max_results_per_source: int = 30
    cache_discoveries: bool = True
    max_citation_depth: int = 1
    per_source_timeout_s: float = 20.0


class Config(_Model):
    library: LibraryConfig = Field(default_factory=LibraryConfig)
    ragflow: RagflowConfig = Field(default_factory=RagflowConfig)
    embedding: EmbeddingServiceConfig = Field(default_factory=EmbeddingServiceConfig)
    mineru: MineruServiceConfig = Field(default_factory=MineruServiceConfig)
    parser: ParserConfig = Field(default_factory=ParserConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)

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
    explicit = os.environ.get("RESEARCH_LIBRARY_CONFIG")
    if explicit:
        p = Path(explicit).expanduser()
        if not p.is_file():
            raise FileNotFoundError(f"RESEARCH_LIBRARY_CONFIG={explicit} does not exist")
        return p
    for candidate in (
        Path("config.yaml"),
        Path("~/.config/research-library/config.yaml").expanduser(),
    ):
        if candidate.is_file():
            return candidate
    return None


def load_config(path: Path | None = None) -> Config:
    load_env_file(Path(os.environ.get("RESEARCH_LIBRARY_SECRETS", DEFAULT_SECRETS)))
    path = path or find_config_file()
    data: dict = {}
    if path is not None:
        data = yaml.safe_load(path.read_text()) or {}
    cfg = Config.model_validate(data)
    home_override = os.environ.get("RESEARCH_LIBRARY_HOME")
    if home_override:
        cfg.library.home = Path(home_override)
    return cfg
