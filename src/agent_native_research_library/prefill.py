"""Supervised, local Prefill coordinator. Only the host can search, meter or stop children."""

import fcntl
import hashlib
import json
import os
import shutil
import tempfile
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from . import native_search, progress, search_receipts, survey_intake
from .errors import LibraryMoved
from .ingest import Permanent
from .library import Library, LibraryError
from .research_policy import research_policy
from .storage import _fsync_path, hash_file

Row = dict[str, Any]
Key = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,31}$")]
Text = Annotated[str, Field(min_length=1, max_length=600, pattern=r"\S")]
Count = Annotated[int, Field(ge=0)]
Positive = Annotated[int, Field(gt=0)]
Tier = Literal["core", "related", "uncertain", "excluded"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Pin(Strict):
    run: Key
    number: Positive


class Route(Strict):
    id: Key
    family: Text
    provider: Key
    query: Text
    since: date | None = None


class Budget(Strict):
    queries: Positive
    candidates: Positive
    files: Count
    bytes: Count
    tokens: Positive
    retries: Count
    scouts: Count
    downloads: Positive
    min_free: Positive
    low: Positive
    high: Positive
    provider_seconds: dict[Key, Positive]


class Start(Strict):
    op: Literal["start"]
    domain: Key
    scope: Text
    exclusions: Text
    cutoff: date
    deadline: datetime
    budget: Budget
    routes: list[Route]
    mode: Literal["bootstrap", "refresh", "expand"] = "bootstrap"
    parent: Pin | None = None
    gap: Text | None = None


class Extend(Strict):
    op: Literal["extend"]
    routes: list[Route] = Field(min_length=1)
    reason: Text


class Reserve(Strict):
    op: Literal["reserve"]
    id: Key
    actor: Text
    provider: Key
    route: Key | None = None
    candidate: Key | None = None
    scout: bool = False
    tokens: Positive
    candidates: Count = 0
    bytes: Count = 0
    retry_after: Key | None = None
    page_after: Key | None = None


class Lead(Strict):
    source_url: Text
    title: Text
    identifiers: list[Text] = Field(default_factory=list, max_length=24)
    version_label: Text
    published_at: date | None = None
    retrieved_at: date
    abstract: str | None = Field(default=None, max_length=32000, pattern=r"\S")
    missing: Text | None = None
    tier: Tier
    reason: Text

    @model_validator(mode="after")
    def check(self) -> Self:
        if (self.abstract is None) != (self.missing is not None):
            raise ValueError("supply an abstract or a missing reason")
        if not self.abstract and self.tier != "uncertain":
            raise ValueError("title-only leads must remain uncertain")
        return self


class Finish(Strict):
    op: Literal["finish"]
    id: Key
    outcome: Literal["ok", "failed", "not_run", "cancelled"]
    detail: Text
    tokens: Count | None = None
    bytes: Count | None = None
    count: Count | None = None
    leads: list[Lead] = Field(default_factory=list)
    path: Text | None = None
    cooldown: Count = 0


class Metadata(Strict):
    op: Literal["metadata"]
    candidate: Key
    reason: Text


class Checkpoint(Strict):
    op: Literal["resume", "snapshot", "pause", "stop", "drain"]
    reason: Text


Command = Annotated[
    Start | Extend | Reserve | Finish | Metadata | Checkpoint, Field(discriminator="op")
]
COMMAND = TypeAdapter(Command)


def _require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _child(root: Path, name: str) -> Path:
    p = root / TypeAdapter(Key).validate_python(name)
    _require(not p.is_symlink(), "symlink in run path")
    return p


def _write(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.replace(tmp, path)
            _fsync_path(path.parent)
        finally:
            tmp.unlink(missing_ok=True)


def _encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def _root(root: Path) -> Path:
    _require(
        root.is_absolute() and root.resolve(strict=True) == root and root.is_dir(),
        "use an existing absolute trusted root without links",
    )
    return root


def _read(lib: Library, directory: Path, *, frozen: bool = False) -> Row:
    data = _child(directory, "run.json").read_bytes()
    if frozen:
        expected = _child(directory, "complete").read_text()
        _require(hashlib.blake2b(data).hexdigest() == expected, "invalid snapshot")
    state: Row = json.loads(data)
    _require(
        state["format"] == 1 and state["library"] == lib.registry.library_id(),
        "incompatible library or format",
    )
    return state


def _chain(lib: Library, root: Path, pin: Pin) -> list[Row]:
    chain: list[Row] = []
    seen: set[str] = set()
    while True:
        _require(pin.run not in seen, "parent cycle")
        seen.add(pin.run)
        directory = _child(_child(_child(root, pin.run), "snapshots"), str(pin.number))
        state = _read(lib, directory, frozen=True)
        _require(state["run"] == pin.run and state["number"] == pin.number, "wrong snapshot")
        if chain:
            _compatible(chain[-1]["brief"], state["brief"])
        chain.append(state)
        if not state["brief"]["parent"]:
            return chain
        pin = Pin.model_validate(state["brief"]["parent"])


def _compatible(new: Row, old: Row) -> None:
    _require(
        all(new[k] == old[k] for k in ("domain", "scope", "exclusions")),
        "incompatible parent scope",
    )
    _require(
        new["cutoff"] > old["cutoff"]
        if new["mode"] == "refresh"
        else new["cutoff"] == old["cutoff"],
        "incompatible parent cutoff",
    )


def _extend(s: Row, routes: list[Route]) -> None:
    for r in routes:
        _require(
            r.id not in s["routes"]
            and r.id not in s.get("ancestor_routes", [])
            and r.provider in s["budget"]["provider_seconds"],
            "duplicate route or unapproved provider",
        )
        _require(not r.since or r.since.isoformat() <= s["brief"]["cutoff"], "inverted route dates")
        s["routes"][r.id] = r.model_dump(mode="json")


def _start(lib: Library, root: Path, run: str, cmd: Start, now: datetime) -> Row:
    _require(
        cmd.deadline.tzinfo and cmd.deadline > now and cmd.cutoff <= now.date(),
        "invalid deadline or cutoff",
    )
    _require(cmd.budget.low < cmd.budget.high, "invalid watermarks")
    _require(
        (cmd.mode == "bootstrap") == (cmd.parent is None)
        and (cmd.mode == "expand") == (cmd.gap is not None),
        "invalid parent or expansion gap",
    )
    brief = cmd.model_dump(mode="json", exclude={"routes", "budget"})
    s: Row = dict(
        format=1,
        library=lib.registry.library_id(),
        run=run,
        project="prefill." + cmd.domain,
        brief=brief,
        budget=cmd.budget.model_dump(),
        started=now.isoformat(),
        routes={},
        grants={},
        next={},
        candidates={},
        events=[],
        stopped=False,
        paused=False,
        throttled=False,
        number=0,
    )
    if cmd.parent:
        parents = _chain(lib, root, cmd.parent)
        _compatible(brief, parents[0]["brief"])
        _require(all(p["run"] != run for p in parents), "parent cycle")
        prior: dict[str, Row] = {}
        for p in reversed(parents):
            for key, route in p["routes"].items():
                if cmd.mode == "refresh":
                    prior[key] = dict(route)
                    if key in p["coverage"]["executed"]:
                        prior[key]["since"] = p["brief"]["cutoff"]
                else:
                    _require(
                        all(r.id != key for r in cmd.routes), "expansion needs fresh route IDs"
                    )
        if cmd.mode == "expand":
            s["ancestor_routes"] = sorted({k for p in parents for k in p["routes"]})
        _extend(s, [Route.model_validate_json(_encode(r)) for r in prior.values()])
    _extend(s, cmd.routes)
    _require(s["routes"], "empty search plan")
    return s


def _paper(lead: Row) -> Row:
    return {
        k: lead[k]
        for k in (
            "source_url",
            "identifiers",
            "version_label",
            "title",
            "published_at",
            "retrieved_at",
            "abstract",
        )
        if lead.get(k)
    }


def _merge(s: Row, g: Row, lead: Lead) -> None:
    data = lead.model_dump(mode="json")
    record, source, label = survey_intake._record(_paper(data) | {"source_kind": "paper"})
    aliases = [[i.namespace.value, i.value] for i in record.identifiers]
    matches = [
        c
        for c in s["candidates"].values()
        if c["edition"] == [source, label] and any(a in c["aliases"] for a in aliases)
    ]
    combined = aliases + [pair for c in matches for pair in c["aliases"]]
    conflict = len(matches) > 1 or any(
        ns != "url" and any(n == ns and v != value for n, v in combined) for ns, value in combined
    )
    if conflict:
        for c in matches:
            c["tier"] = "uncertain"
            c["identity_conflict"] = True
        raise ValueError("ambiguous identity or contradictory identifiers")
    if matches:
        c = matches[0]
        for ns, value in aliases:
            if [ns, value] not in c["aliases"]:
                c["aliases"].append([ns, value])
        # Only abstract-based decisions can disagree; a title-only sighting is not a vote.
        if lead.abstract and not c.get("identity_conflict"):
            if not c["paper"].get("abstract"):
                c["paper"] = _paper(data)
                c["tier"] = lead.tier
            elif c["tier"] != lead.tier:
                c["tier"] = "uncertain"
    else:
        key = f"c{len(s['candidates']) + 1}"
        c = s["candidates"][key] = dict(
            id=key,
            aliases=aliases,
            edition=[source, label],
            paper=_paper(data),
            tier=lead.tier,
            screenings=[],
            intents=[],
        )
    c["screenings"].append(
        dict(
            grant=g["id"],
            route=g["route"],
            actor=g["actor"],
            basis="abstract_only" if lead.abstract else "title",
            **data,
        )
    )


def _reuse(lib: Library, c: Row) -> bool:
    ids = {pid for ns, val in c["aliases"] if (pid := lib.registry.resolve_paper(ns, val))}
    _require(len(ids) <= 1, "ambiguous library identity")
    if not ids:
        return False
    versions = [
        v
        for v in lib.registry.versions_of(ids.pop())
        if [v["source"], v["version_label"]] == c["edition"] and v["digest"]
    ]
    if not versions:
        return False
    _require(
        len(versions) == 1 and versions[0]["integrity"] != "byte_conflict",
        "conflicting archived edition",
    )
    v = versions[0]
    path = lib.archive.artifact_path(v["digest"], v["media_type"])
    _require(path.is_file() and hash_file(path) == v["digest"], "archive integrity gap")
    c["reused"] = dict(paper_id=v["paper_id"], version_id=v["version_id"])
    return True


def _usage(s: Row) -> Row:
    total = Counter(
        {k: 0 for k in ("queries", "candidates", "tokens", "files", "bytes", "retries")}
    )
    for g in s["grants"].values():
        total.update(
            queries=int(bool(g["route"])),
            files=int(bool(g["candidate"])),
            retries=int(bool(g["retry_after"])),
        )
        for k in ("tokens", "bytes", "candidates"):
            total[k] += g.get("charged", g)[k]
    return dict(total)


def _active(s: Row) -> list[Row]:
    return [g for g in s["grants"].values() if "charged" not in g]


class BacklogPause(ValueError):
    """Persist hysteresis, but never commit a refused allocation."""


def _pressure(lib: Library, s: Row, extra: int) -> None:
    jobs = lib.registry.jobs_summary()["by_state"]
    pending = sum(jobs.get(k, 0) for k in ("queued", "retry_wait", "leased"))
    b = s["budget"]
    live = sum(bool(g["candidate"]) for g in _active(s))
    s["throttled"] = pending + live >= b["high"] or (s["throttled"] and pending >= b["low"])
    if s["throttled"]:
        raise BacklogPause("backlog pause")
    needed = b["min_free"] + extra + sum(g["bytes"] for g in _active(s))
    _require(shutil.disk_usage(lib.cfg.home).free >= needed, "insufficient disk")


def _reserve(lib: Library, s: Row, r: Reserve, now: datetime) -> Row:
    _require(
        r.id not in s["grants"] and bool(r.route) != bool(r.candidate),
        "need a fresh grant for one route or download",
    )
    b = s["budget"]
    live = _active(s)
    _require(
        r.provider in b["provider_seconds"] and now.timestamp() >= s["next"].get(r.provider, 0),
        "provider blocked",
    )
    if r.scout:
        limit = research_policy(lib.cfg.agents, "host", "research-prefill")["scout"]["max_parallel"]
        _require(sum(g["scout"] for g in live) < min(limit, b["scouts"]), "no scout slot")
    if r.route:
        _require(r.route in s["routes"], "unknown route")
        _require(
            s["routes"][r.route]["provider"] == r.provider and not r.bytes,
            "invalid query allocation",
        )
    else:
        assert r.candidate
        _require(r.candidate in s["candidates"] and not r.page_after, "invalid download target")
        c = s["candidates"][r.candidate]
        _require(
            c["tier"] in ("core", "related") and r.bytes and not r.candidates, "invalid download"
        )
        if _reuse(lib, c):
            return {"reused": c["reused"]}
        _require(
            not any(i["digest"] and i.get("status") != "rejected" for i in c["intents"]),
            "file already submitted",
        )
        _require(
            sum(bool(g["candidate"]) for g in live) < b["downloads"], "download slots occupied"
        )
        _pressure(lib, s, r.bytes)
    previous = [
        g for g in s["grants"].values() if (g["route"], g["candidate"]) == (r.route, r.candidate)
    ]
    if r.page_after:
        _require(
            not r.retry_after
            and previous
            and previous[-1]["id"] == r.page_after
            and previous[-1].get("outcome") == "ok",
            "invalid page continuation",
        )
    else:
        _require(
            not previous
            and not r.retry_after
            or previous
            and previous[-1]["id"] == r.retry_after
            and "charged" in previous[-1],
            "live owner or missing retry reference",
        )
    s["grants"][r.id] = dict(**r.model_dump(), started=now.isoformat())
    _require(all(v <= b[k] for k, v in _usage(s).items()), "budget exceeded")
    s["next"][r.provider] = now.timestamp() + b["provider_seconds"][r.provider]
    return {"granted": r.id, "deadline": s["brief"]["deadline"]}


def _intent(lib: Library, s: Row, c: Row, path: str | None, limit: int = 0) -> None:
    _require(not c.get("identity_conflict"), "unresolved identity conflict")
    _require(c["tier"] != "excluded", "excluded lead")
    _require(not path or c["tier"] in ("core", "related"), "screening changed; defer file")
    if not path and _reuse(lib, c):
        return
    prior = any(i.get("status") != "rejected" for i in c["intents"])
    _require(path or not prior, "already submitted")
    payload = dict(
        **c["paper"],
        item_id=c["id"],
        source_kind="paper",
        task_id=s["run"] + "/screen/intake",
        read_scope="abstract_only"
        if c["paper"].get("abstract")
        and not any(
            i["status"] != "rejected" and i["payload"]["read_scope"] == "abstract_only"
            for i in c["intents"]
        )
        else "unknown",
    )
    digest = None
    if path:
        _require(Path(path).is_absolute(), "use absolute staging path")
        with os.fdopen(survey_intake._open_source(lib, path), "rb") as f:
            _require(0 < os.fstat(f.fileno()).st_size <= limit, "invalid transfer size")
            digest = hashlib.file_digest(f, lambda: hashlib.blake2b(digest_size=32)).hexdigest()
        if _reuse(lib, c):
            version = lib.registry.get_version(c["reused"]["version_id"])
            if version and version["digest"] == digest:
                return
            c["conflicting_download"] = digest
            return
        payload.update(path=path, media_type="application/pdf")
    survey_intake.SurveyItem.model_validate(payload)
    c["intents"].append(
        dict(submission_id="pf-" + uuid4().hex, payload=payload, digest=digest, status="pending")
    )


def _finish(lib: Library, s: Row, f: Finish, now: datetime) -> None:
    _require(f.id in s["grants"], "unknown grant")
    g = s["grants"][f.id]
    _require("charged" not in g, "grant already closed")
    ok = f.outcome == "ok"
    charge = dict(
        tokens=f.tokens if f.tokens is not None else g["tokens"],
        bytes=f.bytes if f.bytes is not None else g["bytes"],
        candidates=len(f.leads) if ok else g["candidates"],
    )
    excess = {k: v - g[k] for k, v in charge.items() if v > g[k]}
    if excess:
        g["excess"] = excess
        s["stopped"] = True
        s.setdefault("stop_reason", "Host exceeded grant; reconcile actual spend.")
    if g["route"]:
        r = s["routes"][g["route"]]
        _require(
            not f.path and (ok or not f.leads) and (f.count or 0) >= len(f.leads),
            "invalid query result",
        )
        receipt = search_receipts.SearchReceipt(
            receipt_id="pf-" + uuid4().hex,
            task_id=f"{s['run']}/{r['id']}/search",
            source=r["provider"],
            query=r["query"],
            purpose="survey",
            cutoff_date=s["brief"]["cutoff"],
            window_from=int(r["since"][:4]) if r["since"] else None,
            status="failed" if f.outcome == "cancelled" else f.outcome,
            count=f.count,
            detail=f.detail,
            hits=[lead.source_url for lead in f.leads if len(lead.source_url) <= 500][:50],
        )
        g["receipt"] = receipt.model_dump()
        for lead in f.leads:
            try:
                _merge(s, g, lead)
            except (ValueError, Permanent, LibraryError) as exc:
                g.setdefault("quarantine", []).append(
                    dict(
                        lead=lead.model_dump(mode="json"),
                        error=getattr(exc, "code", type(exc).__name__),
                    )
                )
    else:
        _require(not f.leads and f.count is None and ok == bool(f.path), "invalid download result")
        if f.path:
            try:
                _intent(lib, s, s["candidates"][g["candidate"]], f.path, charge["bytes"])
            except LibraryMoved:
                raise
            except (ValueError, Permanent, LibraryError, OSError) as exc:
                g["deferred_file"] = dict(
                    path=f.path, error=getattr(exc, "code", type(exc).__name__)
                )
    g.update(charged=charge, outcome=f.outcome, detail=f.detail, finished=now.isoformat())
    s["next"][g["provider"]] = max(s["next"][g["provider"]], now.timestamp() + f.cooldown)


def _sync(lib: Library, s: Row, now: datetime | None, *, drain: bool) -> None:
    deadline = datetime.fromisoformat(s["brief"]["deadline"])
    for g in s["grants"].values():
        if "receipt" in g and "receipt_ref" not in g:
            g["receipt_ref"] = search_receipts.record(
                lib, s["project"], search_receipts.SearchReceipt.model_validate(g["receipt"])
            )
    for c in s["candidates"].values():
        for intent in c["intents"]:
            if intent["status"] != "pending":
                continue
            sid = intent["submission_id"]
            found = survey_intake.get_survey_status(lib, sid)["items"]
            if found:
                _require(
                    found[0]["item_id"] == c["id"]
                    and found[0]["source_url"] == intent["payload"]["source_url"],
                    "submission collision",
                )
                intent.update(status="accepted", job_id=found[0]["job_id"])
            elif (drain and intent["digest"]) or (
                not s["stopped"] and not s["paused"] and (now or datetime.now(UTC)) < deadline
            ):
                if (
                    c.get("identity_conflict")
                    or c["tier"] == "excluded"
                    or (intent["digest"] and c["tier"] not in ("core", "related"))
                ):
                    intent.update(status="rejected", error="screening_changed")
                    continue
                try:
                    _pressure(lib, s, 0)
                except ValueError as exc:
                    intent["deferred"] = str(exc)
                    continue
                intent.pop("deferred", None)
                item = survey_intake.SurveyItem.model_validate(intent["payload"])
                try:
                    result = survey_intake._accept(
                        lib, sid, s["project"], item, expected_digest=intent["digest"]
                    )
                except LibraryMoved:
                    raise
                except OSError as exc:
                    intent["deferred"] = type(exc).__name__
                except (LibraryError, Permanent, ValueError) as exc:
                    intent.update(status="rejected", error=getattr(exc, "code", type(exc).__name__))
                else:
                    intent.update(status="accepted", job_id=result["job_id"])


def _observe(lib: Library, s: Row) -> None:
    offset = 0
    items: dict[str, Row] = {}
    while True:
        page = progress.get_progress(lib, s["project"], task_prefix=s["run"] + "/", offset=offset)
        items.update({i["submission_id"]: i for i in page["items"]})
        if page["next_offset"] is None:
            break
        offset = page["next_offset"]
    for c in s["candidates"].values():
        tags = {c["tier"]}
        if c.get("identity_conflict"):
            tags.add("identity_conflict")
        if "conflicting_download" in c:
            tags.add("byte_conflict")
        if "reused" in c:
            tags.add("reused")
            version = lib.registry.get_version(c["reused"]["version_id"])
            if version and version.get("digest"):
                tags.update(["archived", "index:" + version["state"]])
                tags.add("search:" + native_search.entry_state(lib, version["digest"])["search"])
        for i in c["intents"]:
            tags.add(i["status"])
            item = items.get(i["submission_id"])
            if not item:
                continue
            i["progress"] = item
            if (item["native"] or {}).get("search"):
                tags.add("search:" + item["native"]["search"])
            tags.add(item["import_state"])
            if not item["version_id"]:
                tags.add("unbound")
                continue
            version = lib.registry.get_version(item["version_id"])
            if version and version.get("digest"):
                tags.add("archived")
                for stage in ("index", "native"):
                    info = item[stage] or {}
                    tags.add(stage + ":" + info.get("state", "unknown"))
                    if info.get("job_state"):
                        tags.add(stage + ":" + info["job_state"])
                if item["integrity"] == "byte_conflict":
                    tags.add("byte_conflict")
            else:
                tags.add("metadata_only")
        if "archived" in tags:
            tags.discard("metadata_only")
        if c["tier"] in ("core", "related") and "archived" not in tags:
            tags.add("acquisition_gap")
        c["readiness"] = sorted(tags)
    executed = {
        g["route"]
        for g in s["grants"].values()
        if g["route"] and g.get("outcome") == "ok" and "receipt_ref" in g
    }
    s["coverage"] = dict(executed=sorted(executed), missing=sorted(set(s["routes"]) - executed))
    s["counts"] = dict(Counter(tag for c in s["candidates"].values() for tag in c["readiness"]))


def _summary(s: Row) -> Row:
    return dict(
        run=s["run"],
        number=s["number"],
        project=s["project"],
        brief=s["brief"],
        checkpoint=s["checkpoint"],
        operation=s["events"][-1]["op"],
        reason=s["events"][-1].get("reason"),
        stop_reason=s.get("stop_reason"),
        limits=s["budget"],
        outcomes=dict(Counter(g.get("outcome", "live") for g in s["grants"].values())),
        quarantined=sum(len(g.get("quarantine", [])) for g in s["grants"].values()),
        deferred_files=[g["id"] for g in s["grants"].values() if "deferred_file" in g],
        overruns={g["id"]: g["excess"] for g in s["grants"].values() if "excess" in g},
        stopped=s["stopped"],
        paused=s["paused"],
        throttled=s["throttled"],
        live=[g["id"] for g in _active(s)],
        used_or_reserved=_usage(s),
        counts=s.get("counts"),
        coverage=s.get("coverage"),
        observed_at=s.get("observed_at"),
        pending_files=[
            c["id"]
            for c in s["candidates"].values()
            if any(i["digest"] and i["status"] == "pending" for i in c["intents"])
        ],
        candidates=len(s["candidates"]),
    )


def _publish(directory: Path, s: Row) -> None:
    snapshots = _child(directory, "snapshots")
    snapshots.mkdir(exist_ok=True)
    _fsync_path(directory)
    while True:
        s["number"] += 1
        dest = _child(snapshots, str(s["number"]))
        if not dest.exists():
            break
    data = _encode(s)
    report = [
        "# Prefill handoff",
        "",
        "Host-reported discovery and abstract screening only. Full-text review, verification and synthesis: not performed.",
        "Counts overlap and refer to distinct candidates. Recheck worker state before use. Inspect missing routes and unfinished grants before resuming.",
        "",
        json.dumps(_summary(s), indent=2),
    ]
    with tempfile.TemporaryDirectory(dir=snapshots) as temp:
        stage = Path(temp)
        _write(stage / "run.json", data)
        _write(stage / "prefill-report.md", "\n".join(report).encode())
        _write(stage / "complete", hashlib.blake2b(data).hexdigest().encode())
        stage.rename(dest)
        _fsync_path(snapshots)


def apply(
    lib: Library,
    root: Path,
    run: str,
    command: bytes,
    *,
    now: datetime | None = None,
    foreground_host: Any = None,
    cache_binding: tuple[str, str, str] | None = None,
) -> Row:
    """One locked transaction. Durable intent precedes any registry write."""
    if foreground_host is not None:
        from . import foreground

        _require(now is None, "host clock required")
        return foreground.apply(lib, root, run, command, foreground_host, cache_binding)
    _require(cache_binding is None, "cache binding needs a verified host")
    cmd = COMMAND.validate_json(command)
    directory = _child(_root(root), run)
    if isinstance(cmd, Start):
        directory.mkdir(mode=0o700, exist_ok=True)
        _fsync_path(root)
    with _child(directory, "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        fixed_clock = now
        now = now or datetime.now(UTC)
        path = _child(directory, "run.json")
        result: Row = {}
        if isinstance(cmd, Start):
            _require(not path.exists(), "existing run")
            s = _start(lib, root, run, cmd, now)
        else:
            s = _read(lib, directory)
            _require(s["run"] == run, "wrong run")
            if not isinstance(cmd, (Checkpoint, Finish)):
                _require(
                    not s["paused"]
                    and not s["stopped"]
                    and now < datetime.fromisoformat(s["brief"]["deadline"]),
                    "closed or expired",
                )
            if isinstance(cmd, Extend):
                _extend(s, cmd.routes)
            elif isinstance(cmd, (Reserve, Metadata)):
                try:
                    if isinstance(cmd, Reserve):
                        result = _reserve(lib, s, cmd, now)
                    else:
                        _pressure(lib, s, 0)
                        _require(cmd.candidate in s["candidates"], "unknown candidate")
                        _intent(lib, s, s["candidates"][cmd.candidate], None)
                except BacklogPause:
                    _write(path, _encode(s))
                    raise
            elif isinstance(cmd, Finish):
                _finish(lib, s, cmd, now)
            elif cmd.op == "drain":
                _require(
                    s["stopped"] or now >= datetime.fromisoformat(s["brief"]["deadline"]),
                    "drain requires closed run",
                )
            elif cmd.op == "stop":
                s["stopped"] = True
                s.setdefault("stop_reason", cmd.reason)
            elif cmd.op == "pause":
                s["paused"] = True
            elif cmd.op == "resume":
                s["paused"] = False
        s["checkpoint"] = now.isoformat()
        s["events"].append(
            dict(
                at=s["checkpoint"],
                **cmd.model_dump(mode="json", exclude={"leads", "routes", "budget"}),
            )
        )
        _write(path, _encode(s))
        if isinstance(cmd, (Reserve, Start, Extend)):
            return _summary(s) | result
        try:
            _sync(lib, s, fixed_clock, drain=cmd.op == "drain")
            if isinstance(cmd, Checkpoint):
                _observe(lib, s)
                s["observed_at"] = s["checkpoint"]
                if cmd.op in ("snapshot", "stop"):
                    _publish(directory, s)
            _write(path, _encode(s))
        except Exception as exc:
            raise RuntimeError(
                f"{cmd.op} committed; reconciliation incomplete ({type(exc).__name__}). Inspect the run before resuming; do not repeat the command."
            ) from exc
        return _summary(s) | result


def inspect(
    lib: Library,
    root: Path,
    run: str,
    number: int,
    *,
    tier: Tier | None = None,
    family: str | None = None,
    readiness: str | None = None,
    offset: int = 0,
    limit: int = 20,
    section: str = "candidates",
) -> Row:
    _require(offset >= 0 and 1 <= limit <= 100, "invalid page")
    _require(section in ("candidates", "routes", "grants", "events"), "invalid section")
    s, *parents = _chain(lib, _root(root), Pin(run=run, number=number))
    rows = list(s[section].values()) if section != "events" else s[section]
    if section == "candidates":
        rows = [
            c
            for c in rows
            if (not tier or c["tier"] == tier)
            and (not readiness or readiness in c["readiness"])
            and (
                not family
                or any(s["routes"][a["route"]]["family"] == family for a in c["screenings"])
            )
        ]
    return _summary(s) | dict(
        parents=[{"run": p["run"], "number": p["number"]} for p in parents],
        items=rows[offset : offset + limit],
        next_offset=offset + limit if len(rows) > offset + limit else None,
    )


def listing(lib: Library, root: Path, offset: int = 0, limit: int = 20) -> Row:
    _require(offset >= 0 and 1 <= limit <= 100, "invalid page")
    rows = []
    for directory in sorted(_root(root).iterdir()):
        if directory.is_symlink() or not directory.is_dir():
            continue
        try:
            s = _read(lib, directory)
            _require(directory.name == s["run"], "wrong run")
            rows.append(_summary(s))
        except (ValueError, KeyError, OSError, TypeError):
            continue
    return dict(
        items=rows[offset : offset + limit],
        next_offset=offset + limit if len(rows) > offset + limit else None,
    )
