"""Public source observations, kept apart from the submitter's hints."""

import re
from typing import Any, Literal

from pydantic import Field

from ..autonomy import Strict
from ..dates import normalise_date


class SourceFacts(Strict):
    source: str
    edition: str | None = None  # edition described by these facts, not necessarily the PDF
    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    abstract: str | None = None
    published: str | None = None
    date_kind: Literal["preprint_v1", "publication"] = "publication"

    def supplement(self, previous: "SourceFacts | None") -> "SourceFacts":
        """A retry can omit fields, but a different edition cannot explain them."""
        if not previous or previous.edition != self.edition:
            return self
        # OpenReview can remove public access to a field between attempts.
        if self.edition and self.edition.startswith("openreview:"):
            return self
        return self.model_copy(
            update={
                name: getattr(previous, name)
                for name in ("title", "authors", "abstract", "published")
                if not getattr(self, name)
            }
        )


def text(value: Any, limit: int) -> str | None:
    """Drop malformed optional fields rather than truncating them or losing the PDF."""
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    if not value or len(value) > limit or re.search(r"[\x00-\x1f\ud800-\udfff]", value):
        return None
    return value


def authors(values: Any) -> list[str]:
    if not isinstance(values, list) or len(values) > 300:
        return []
    names = []
    for value in values:
        name = text(value, 600)
        if not name or name.casefold() in {"anonymous", "anonymous authors", "et al."}:
            return []
        names.append(name)
    # Leave room for the abstract and identifiers in the intake envelope.
    return names if sum(len(name.encode()) for name in names) <= 64000 else []


def day(value: Any) -> str | None:
    normalized = normalise_date(value)
    return normalized[0] if normalized else None
