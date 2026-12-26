"""Host-reported search attempts. Never fetch results or infer searches from library intake."""

from __future__ import annotations

import json
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .errors import LibraryError
from .labels import task_label
from .library import Library
from .novelty import check_claim_id, project_label, today
from .registry import new_id
from .schemas import utcnow


class SearchReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    receipt_id: str
    task_id: str
    query: str = Field(min_length=1, max_length=1500)
    source: str = Field(min_length=1, max_length=100)
    purpose: Literal["survey", "window", "unbounded", "rephrase", "citation"]
    cutoff_date: str
    window_from: int | None = Field(default=None, ge=1)
    window_to: int | None = Field(default=None, ge=1)
    status: Literal["ok", "failed", "not_run"]
    count: int | None = Field(default=None, ge=0)
    detail: str = Field(default="", max_length=1000)
    hits: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        default_factory=list,
        max_length=50,
        description="Representative public identifiers or URLs as strings, not search-result objects.",
        examples=[["arxiv:2401.12345v1"]],
    )
    claim_id: str | None = None
    claim_revision: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_scope(self) -> SearchReceipt:
        try:
            self.receipt_id = task_label(self.receipt_id, name="receipt_id")
            self.task_id = task_label(self.task_id)
            if self.claim_id is not None:
                self.claim_id = check_claim_id(self.claim_id)
        except LibraryError as error:
            raise ValueError(f"invalid_argument: {error}") from error
        if not self.query.strip() or not self.source.strip():
            raise ValueError("query and source are required")
        cut = date.fromisoformat(self.cutoff_date)
        if cut.isoformat() != self.cutoff_date or self.cutoff_date > today():
            raise ValueError("expected YYYY-MM-DD no later than today")
        if (self.window_from or 1) > (self.window_to or cut.year) or (
            self.window_to or 1
        ) > cut.year:
            raise ValueError("invalid year window")
        if self.purpose == "unbounded" and self.window_from is not None:
            raise ValueError("unbounded searches have no start year")
        if (self.claim_id is None) != (self.claim_revision is None):
            raise ValueError("claim_id and claim_revision must be supplied together")
        if self.claim_id is not None and self.purpose == "survey":
            raise ValueError("survey searches cannot establish claim coverage")
        if self.purpose == "window" and self.window_from is None:
            raise ValueError("window searches require a start year")
        if self.status == "ok":
            if self.count is None or self.count < len(self.hits):
                raise ValueError("report the number of results observed, including zero")
        elif self.count is not None or self.hits or not self.detail.strip():
            raise ValueError("failed or unexecuted searches need a reason and no results")
        return self


def record(lib: Library, project: str, receipt: SearchReceipt) -> dict[str, Any]:
    project = project_label(project)
    r = receipt
    payload = receipt.model_dump_json()
    source = {
        "source": r.source,
        "status": "unavailable" if r.status == "not_run" else r.status,
        "count": r.count,
    }
    with lib.registry.write() as c:
        previous = c.execute(
            "SELECT run_id, top_hits_json FROM search_runs WHERE owner_uid=anrl_uid() AND project=? AND receipt_id=?",
            (project, r.receipt_id),
        ).fetchone()
        if previous:
            if json.loads(previous[1]) != receipt.model_dump():
                raise LibraryError("conflict", "receipt_id already used with different content")
            return {"run_id": previous[0], "duplicate": True}
        if r.claim_id:
            revision = c.execute(
                "SELECT MAX(revision) FROM novelty_claims WHERE owner_uid=anrl_uid() AND project=? AND claim_id=?",
                (project, r.claim_id),
            ).fetchone()[0]
            if revision != r.claim_revision:
                raise LibraryError("conflict", "unknown claim or stale claim revision")
        rid = new_id()
        c.execute(
            "INSERT INTO search_runs(run_id,project,mode,receipt_id,task_id,claim_id,claim_revision,"
            "query,purpose,window_from,window_to,cutoff_date,sources_json,created_at,top_hits_json) "
            "VALUES(?,?,'host',?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                rid,
                project,
                r.receipt_id,
                r.task_id,
                r.claim_id,
                r.claim_revision,
                r.query,
                r.purpose,
                r.window_from,
                r.window_to,
                r.cutoff_date,
                json.dumps([source]),
                utcnow(),
                payload,
            ),
        )
    return {"run_id": rid, "duplicate": False}


MAX_BATCH = 100


def record_many(lib: Library, project: str, receipts: list[Any]) -> dict[str, Any]:
    """Record a batch of receipts: each item is validated and written on its own (its own
    transaction, the same idempotency and claim-revision rules as ``record``), and gets its own
    result, so one invalid or conflicting item never hides the others. Retry the whole batch with
    the same payloads after a lost acknowledgement: recorded items come back as duplicates."""
    proj = project_label(project)
    if not isinstance(receipts, list) or not receipts:
        raise LibraryError("invalid_argument", "receipts is a non-empty list")
    if len(receipts) > MAX_BATCH:
        raise LibraryError("invalid_argument", f"at most {MAX_BATCH} receipts per batch")
    results: list[dict[str, Any]] = []
    for i, item in enumerate(receipts):
        rid = item.get("receipt_id") if isinstance(item, dict) else None
        base: dict[str, Any] = {"index": i, "receipt_id": rid if isinstance(rid, str) else None}
        try:
            receipt = (
                item if isinstance(item, SearchReceipt) else SearchReceipt.model_validate(item)
            )
            out = record(lib, proj, receipt)
        except ValidationError as e:
            errors = e.errors()
            where = ".".join(map(str, errors[0]["loc"])) if errors else ""
            msg = errors[0]["msg"] if errors else "invalid receipt"
            if errors and errors[0]["loc"][:1] == ("hits",) and errors[0]["type"] == "string_type":
                msg = 'Use strings, e.g. "hits": ["arxiv:2401.12345v1"], not result objects'
            results.append(
                {
                    **base,
                    "ok": False,
                    "error_code": "invalid_argument",
                    "error": f"{where}: {msg}"[:300],
                }
            )
            continue
        except LibraryError as e:
            results.append({**base, "ok": False, "error_code": e.code, "error": str(e)[:300]})
            continue
        results.append({**base, "receipt_id": receipt.receipt_id, "ok": True, **out})
    return {
        "project": proj,
        "results": results,
        "recorded": sum(1 for r in results if r["ok"] and not r["duplicate"]),
        "duplicates": sum(1 for r in results if r["ok"] and r["duplicate"]),
        "errors": sum(1 for r in results if not r["ok"]),
    }


def history(
    lib: Library, project: str, task_prefix: str, offset: int = 0, owner_uid: int | None = None
) -> dict[str, Any]:
    prefix = task_label(task_prefix)
    # A study segment must not consume attempts of a similarly named study (R1 vs R10).
    descendants = prefix if prefix.endswith("/") else prefix + "/"
    if offset < 0:
        raise LibraryError("invalid_argument", "negative offset")
    with lib.registry.read(owner_uid) as c:
        rows = c.execute(
            "SELECT created_at,top_hits_json FROM search_runs WHERE owner_uid=anrl_uid() AND project=? AND mode='host' "
            "AND (task_id=? OR substr(task_id,1,?)=?) ORDER BY rowid LIMIT 21 OFFSET ?",
            (project_label(project), prefix, len(descendants), descendants, offset),
        ).fetchall()
    return {
        "owner_uid": lib.actor_uid if owner_uid is None else owner_uid,
        "receipts": [{"recorded_at": row[0], "receipt": json.loads(row[1])} for row in rows[:20]],
        "next_offset": offset + 20 if len(rows) > 20 else None,
    }
