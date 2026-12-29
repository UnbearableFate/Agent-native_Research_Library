"""Configuration: YAML file + environment, secrets only from the environment.

The config file is ``--config``, else ``$RESEARCH_LIBRARY_CONFIG``, else the service file
``/etc/anrl/config.yaml`` that the release installs (no per-user copy, never the current
directory). A library *is* its config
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
import re
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, model_validator

from .errors import LibraryError
from .settings import Research, parse

DEFAULT_HOME = Path("~/.local/share/research-library")
DEFAULT_SECRETS = Path("~/.config/research-library/secrets.env")
DEFAULT_CONFIG = Path("/etc/anrl/config.yaml")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LibraryConfig(_Model):
    home: Path = DEFAULT_HOME
    backup_dir: Path | None = None
    claude_binary: Path | None = None
    max_pdf_bytes: int = 64 * 1024 * 1024
    # The archive quota counts distinct staged and archived survey bytes. Zero disables it.
    max_archive_bytes: int = 20 * 1024**3
    max_attempts: int = 5
    # How long a worker owns a job before another worker may take it over (crash recovery).
    lease_seconds: float = 120.0
    # Source directories for survey submissions and explicit PDF imports.
    import_dirs: list[Path] = Field(default_factory=list)
    # Credentials and paper text go to ragflow.base_url / embedding.base_url. Refuse anything
    # but loopback unless the owner explicitly opts in (e.g. a reviewed internal host).
    allow_remote_services: bool = False
    outage_max_attempts: int = 40
    # Registry journal mode. "auto": WAL on local filesystems, DELETE on network ones (NFS).
    journal_mode: str = "auto"
    # Where registry.sqlite3 lives; default <home>/registry.sqlite3.
    registry_path: Path | None = None


class RagflowConfig(_Model):
    enabled: bool = True
    # Backpressure for a single parser. Waiting jobs stay durable in the local queue.
    max_in_flight: int | None = Field(None, ge=1, strict=True)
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


class NativeConfig(_Model):
    """Local text of archived born-digital PDFs (PDFium in a bounded subprocess, run only by the
    worker). The first three limits change what an extraction contains and are part of its cache
    key; the last two only decide whether it finishes."""

    directml_device: Literal["auto"] | Annotated[int, Field(ge=0, strict=True)] = "auto"
    directml_python: Path | None = None
    directml_script: str | None = None

    @model_validator(mode="after")
    def _ocr_pair(self) -> NativeConfig:
        from pathlib import PureWindowsPath

        if (self.directml_python is not None or self.directml_script is not None) and not (
            self.directml_python
            and self.directml_python.is_absolute()
            and self.directml_script
            and PureWindowsPath(self.directml_script).is_absolute()
        ):
            raise ValueError("DirectML requires absolute WSL Python and Windows script paths")
        return self

    max_pages: int = Field(2000, ge=1, strict=True)
    max_page_chars: int = Field(200_000, ge=1000, strict=True)
    # the text of one document; quote checks hold it (and its token streams) in the caller's
    # process, so this also bounds their memory per cited version
    max_output_bytes: int = Field(16 * 1024 * 1024, ge=4096, strict=True)
    timeout_s: float = Field(60.0, gt=0)
    memory_mb: int = Field(1024, ge=64, strict=True)


def _is_loopback_host(host: str) -> bool:
    """``localhost`` or a literal loopback IP; DNS names (even ``127.evil.example``) never count."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


Effort = Literal["low", "medium", "high", "xhigh", "max"]
ModelName = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$")]
ReviewTarget = Annotated[
    str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}@(claude|pi|codex)$")
]


class ScoutConfig(_Model):
    max_parallel: int = Field(0, ge=0, strict=True)
    models: list[ModelName] = Field(default_factory=lambda: ["gpt-6-luna", "haiku-5.5"])
    effort: Effort = "xhigh"


class ReviewConfig(_Model):
    mode: Literal["non-interactive"] = "non-interactive"
    allow_scout: bool = True
    models: list[ReviewTarget] = Field(
        default_factory=lambda: ["opus-5.5@claude", "gpt-6.3-astra@pi"]
    )
    effort: Effort = "high"

    @model_validator(mode="after")
    def check_effort(self) -> ReviewConfig:
        if self.effort == "max" and any(m.endswith("@codex") for m in self.models):
            raise ValueError("codex review supports effort through xhigh")
        return self


class AgentsConfig(_Model):
    scout: ScoutConfig = Field(default_factory=ScoutConfig)
    review: ReviewConfig = Field(default_factory=ReviewConfig)


class Config(_Model):
    research: Research | None = None
    agents: AgentsConfig = Field(default_factory=AgentsConfig)
    library: LibraryConfig = Field(default_factory=LibraryConfig)
    ragflow: RagflowConfig = Field(default_factory=RagflowConfig)
    embedding: EmbeddingServiceConfig = Field(default_factory=EmbeddingServiceConfig)
    parser: ParserConfig = Field(default_factory=ParserConfig)
    native: NativeConfig = Field(default_factory=NativeConfig)
    _source: Path | None = PrivateAttr(default=None)

    @classmethod
    def runtime(cls, host: dict, personal: dict) -> Config:
        sections = {"agents", "research"}
        if host.keys() & sections or personal.keys() - sections:
            raise ValueError("Misplaced settings: only user.yaml may contain agents and research")
        return cls.model_validate(host | personal)

    @property
    def config_file(self) -> Path | None:
        """The file this configuration was read from (None: built in code, not loaded)."""
        return self._source

    @model_validator(mode="after")
    def _services_must_be_loopback(self) -> Config:
        if self.library.allow_remote_services:
            return self
        for name, url in (
            ("ragflow.base_url", self.ragflow.base_url),
            ("embedding.base_url", self.embedding.base_url),
        ):
            try:
                host = (urlparse(url).hostname or "").lower()
            except ValueError:  # it would name the address, which may hold a secret
                host = ""
            if not _is_loopback_host(host):
                raise ValueError(
                    f"{name} is not loopback; set library.allow_remote_services: true "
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

    @property
    def native_dir(self) -> Path:
        return self.home / "native"

    @property
    def search_dir(self) -> Path:
        return self.home / "search"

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


def find_config_file() -> Path:
    """``$RESEARCH_LIBRARY_CONFIG`` or the service file :data:`DEFAULT_CONFIG`. A missing file
    fails instead of opening some other library; there is no per-user copy and no cwd lookup
    (stdio MCP servers and hooks run in whatever project directory the agent is in)."""
    explicit = os.environ.get("RESEARCH_LIBRARY_CONFIG")
    if explicit:
        p = Path(explicit).expanduser()
        if not p.is_file():
            raise LibraryError(
                "config_missing", f"RESEARCH_LIBRARY_CONFIG={explicit} does not exist"
            )
        return p
    if not DEFAULT_CONFIG.is_file():
        raise LibraryError(
            "config_missing",
            f"{DEFAULT_CONFIG} does not exist: install the service config "
            "or select a config with --config or RESEARCH_LIBRARY_CONFIG",
        )
    return DEFAULT_CONFIG


def personal_file() -> Path:
    return Path(
        os.environ.get("RESEARCH_LIBRARY_PERSONAL", "~/.config/research-library/user.yaml")
    ).expanduser()


def _settings(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as f:
            return parse(f.read(65537))
    except yaml.MarkedYAMLError as e:
        line = f"line {e.problem_mark.line + 1}: " if e.problem_mark else ""
        problem = re.sub("['\"].*['\"]", "…", e.problem or "invalid YAML")  # it quotes the file
        raise LibraryError("invalid_config", f"{path}: {line}{problem}") from None
    except (ValueError, yaml.YAMLError) as e:
        raise LibraryError("invalid_config", f"{path}: {e}") from None


def load_config(path: Path | None = None) -> Config:
    """The settings of the service file and of the caller's personal file. A mistake in them is
    ``invalid_config``: it names the file and the key, never the value, which may be a secret (nor
    does the traceback: the errors of the parsers, which show it, are not chained)."""
    load_env_file(Path(os.environ.get("RESEARCH_LIBRARY_SECRETS", DEFAULT_SECRETS)))
    path = path or find_config_file()
    data = _settings(path)
    personal = personal_file()
    try:
        user = _settings(personal)
    except FileNotFoundError:
        user = {}
    try:
        cfg = Config.runtime(data, user)
    except ValidationError as e:
        first = e.errors(include_input=False, include_url=False)[0]
        source = personal if first["loc"] and first["loc"][0] in user else path
        key = ".".join(map(str, first["loc"]))  # none for a check of several settings
        where = f"{source}: {key}" if key else source
        raise LibraryError("invalid_config", f"{where}: {first['msg']}") from None
    except ValueError as e:
        raise LibraryError("invalid_config", f"{path}, {personal}: {e}") from None
    cfg._source = path.expanduser().absolute()
    return cfg
