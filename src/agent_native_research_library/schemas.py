"""Shared data contracts. Plain, serialisable, no behaviour beyond validation."""

from __future__ import annotations

import enum
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def utcnow() -> str:
    """UTC ISO-8601 timestamp with second precision, e.g. ``2026-12-09T10:00:00Z``."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class Namespace(enum.StrEnum):
    ARXIV = "arxiv"
    DOI = "doi"
    OPENREVIEW = "openreview"
    S2 = "s2"
    OPENALEX = "openalex"
    URL = "url"  # a landing/PDF URL with no stronger identifier
    LOCAL = "local"  # content identity of an explicitly imported local PDF (BLAKE2b-256)


# Identifier namespaces that unambiguously name one paper. ``url`` is not one of them.
STRONG_NAMESPACES = frozenset(
    {
        Namespace.ARXIV,
        Namespace.DOI,
        Namespace.OPENREVIEW,
        Namespace.S2,
        Namespace.OPENALEX,
        Namespace.LOCAL,
    }
)


class Action(enum.StrEnum):
    """What an agent observably did with a paper. Never implies a stronger action."""

    DISCOVERED = "discovered"
    FETCHED = "fetched"
    READ = "read"
    CITED = "cited"


class AccessState(enum.StrEnum):
    METADATA_ONLY = "metadata_only"
    ABSTRACT_AVAILABLE = "abstract_available"
    FULLTEXT_AVAILABLE = "fulltext_available"


class ReadScope(enum.StrEnum):
    UNKNOWN = "unknown"
    ABSTRACT_ONLY = "abstract_only"
    SECTIONS = "sections"
    FULL_TEXT = "full_text"


class VersionState(enum.StrEnum):
    METADATA_ONLY = "metadata_only"
    ARCHIVED = "archived"
    UPLOADED = "uploaded"
    PARSING = "parsing"
    INDEXED = "indexed"
    PARSE_FAILED = "parse_failed"
    ACCESS_UNAVAILABLE = "access_unavailable"


class JobState(enum.StrEnum):
    QUEUED = "queued"
    LEASED = "leased"
    SUCCEEDED = "succeeded"
    RETRY_WAIT = "retry_wait"
    PERMANENT_FAILURE = "permanent_failure"


class SearchMode(enum.StrEnum):
    LOCAL_ONLY = "local_only"
    ONLINE_ONLY = "online_only"
    HYBRID = "hybrid"


class PaperIdentifier(BaseModel):
    """A normalised identifier. ``version`` is kept separately from ``value``."""

    model_config = ConfigDict(frozen=True)

    namespace: Namespace
    value: str
    version: str | None = None  # e.g. "v2" for arXiv; None when unspecified

    def __str__(self) -> str:
        """Canonical form accepted back by ``parse_identifier`` (round-trips).

        arXiv versions are suffixed (``2402.12345v2``); other namespaces use ``@``, because a
        bare concatenation would name a different identifier (OpenReview forum + revision).
        """
        if self.namespace is Namespace.ARXIV:
            return f"arxiv:{self.value}{self.version or ''}"
        v = f"{self.value}@{self.version}" if self.version else self.value
        return f"{self.namespace.value}:{v}"


class PaperDate(BaseModel):
    """One date a source reported for a paper. ``kind`` says what it means (see ``dates.py``)."""

    kind: str  # preprint_v1 | publication | submitted | arxiv_version
    value: str | int | float  # as reported: ISO text, RFC 2822, or epoch milliseconds
    detail: str | None = None  # source version label for latest_version / arxiv_version


class PaperRecord(BaseModel):
    """Bibliographic metadata as reported by a source. Unknown fields stay ``None``."""

    identifiers: list[PaperIdentifier]
    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    abstract: str | None = None
    year: int | None = None
    venue: str | None = None
    published: str | None = None  # source-reported date, ISO-8601 date or datetime
    dates: list[PaperDate] = Field(default_factory=list)  # typed dates, see dates.py
    source_url: str | None = None  # landing page
    pdf_url: str | None = None  # direct legal PDF location, if the source gives one
    license: str | None = None
    source: str  # provider name, e.g. "arxiv"
    version: str | None = None  # source version label, e.g. "v2"
    extra: dict[str, Any] = Field(default_factory=dict)


class SearchFilters(BaseModel):
    year_from: int | None = None
    year_to: int | None = None
    sources: list[str] | None = None
    publication_status: Literal["preprint", "published", "any"] = "any"
    project: str | None = None


class SearchPage(BaseModel):
    provider: str
    query: str
    records: list[PaperRecord]
    next_cursor: str | None = None
    total: int | None = None
    # Filters the provider could not apply exactly (reported, never silently dropped).
    unsupported_filters: list[str] = Field(default_factory=list)
    # Records the provider returned that could not be normalised (schema drift, odd data):
    # skipped and counted instead of failing the whole page.
    skipped_records: int = 0
