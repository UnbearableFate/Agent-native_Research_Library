"""Provider-reported dates and the "first public" rule (ADR 0009, decision 8).

Providers report dates with different meanings and precision:

* ``preprint_v1``: the date version 1 of an arXiv paper was announced/submitted (public).
* ``publication``: the date a provider gives as publication (a venue or version-of-record date,
  or an OpenReview ``pdate``); public by definition.
* ``submitted``: when a record was *created* (OpenReview ``cdate``). A double-blind submission is
  private until the decision, so this is shown but **never** used as a first-public date.
* ``arxiv_version``: the date of one numbered arXiv version (``detail`` holds the label such as
  ``v2``). Never used as a first-public date except through ``preprint_v1``.

The first public date is the *earliest reported* public date: each public claim says "the paper was
public no later than the end of its period", so the claim with the earliest end wins (day
precision beats month beats year on ties). A year-only 2017 beats a day-precision 2018 date,
because the paper must already have been public by the end of 2017. It is only as good as the
providers: an arXiv ``published`` is the submission time (the paper is announced 0-3 working days
later) and Crossref/OpenAlex dates can be issue or cover dates, so the value may precede the day
the paper could actually be read. Treat a date within days of a cut-off as uncertain.
"""

from __future__ import annotations

import calendar
import re
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from typing import Any

PUBLIC_KINDS = frozenset({"preprint_v1", "publication"})
_PRECISION_RANK = {"day": 0, "month": 1, "year": 2}
_YMD = re.compile(r"^(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?(?:[T ].*)?$")
_MIN_YEAR = 1800


def normalise_date(value: Any) -> tuple[str, str] | None:
    """``(text, precision)`` for a provider date, or ``None`` if it cannot be trusted.

    Accepts ``YYYY``, ``YYYY-MM``, ``YYYY-MM-DD``, ISO datetimes, RFC 2822 dates and epoch
    milliseconds/seconds. Datetimes are reduced to their UTC date. Years outside
    ``1800..next year`` are rejected (providers do emit ``0001`` and similar placeholders).
    """
    if value is None or isinstance(value, bool):
        return None
    limit = datetime.now(UTC).year + 1
    if isinstance(value, (int, float)):
        seconds = value / 1000 if value > 10**11 else value  # epoch ms vs s
        try:
            d = datetime.fromtimestamp(seconds, UTC).date()
        except (OverflowError, OSError, ValueError):
            return None
        return (d.isoformat(), "day") if _MIN_YEAR <= d.year <= limit else None
    text = str(value).strip()
    if not text:
        return None
    m = _YMD.match(text)
    if m:
        year = int(m.group(1))
        month = int(m.group(2)) if m.group(2) else None
        day = int(m.group(3)) if m.group(3) else None
        if not _MIN_YEAR <= year <= limit:
            return None
        if month is None:
            return f"{year:04d}", "year"
        if not 1 <= month <= 12:
            return None
        if day is None:
            return f"{year:04d}-{month:02d}", "month"
        try:
            date(year, month, day)
        except ValueError:
            return None
        if "T" in text or " " in text:
            parsed = _parse_datetime(text)
            if parsed is not None:
                return parsed.date().isoformat(), "day"
        return f"{year:04d}-{month:02d}-{day:02d}", "day"
    try:
        dt = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC)
    return (dt.date().isoformat(), "day") if _MIN_YEAR <= dt.year <= limit else None


def reported_year(value: Any) -> int | None:
    """Year of a public date, including partial dates, never of an update or retrieval."""
    normal = normalise_date(value)
    return int(normal[0][:4]) if normal else None


def _parse_datetime(text: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo is not None else dt


def latest_possible(text: str, precision: str) -> str:
    """The last day the (possibly partial) date could stand for."""
    if precision == "day":
        return text
    if precision == "month":
        y, m = (int(p) for p in text.split("-"))
        return f"{y:04d}-{m:02d}-{calendar.monthrange(y, m)[1]:02d}"
    return f"{int(text):04d}-12-31"


def pick_first_public(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The row that gives the tightest first-public bound, or ``None`` (``rows`` need ``kind``,
    ``date``, ``precision``; other keys are passed through)."""
    candidates = [r for r in rows if r["kind"] in PUBLIC_KINDS]
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda r: (
            latest_possible(r["date"], r["precision"]),
            _PRECISION_RANK[r["precision"]],
            r["date"],
            r.get("source") or "",
        ),
    )
