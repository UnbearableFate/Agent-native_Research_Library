"""``research-library`` command line. Every command prints JSON with ``--json``; failures exit 1."""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import httpx
import typer

from . import PROTOCOL, service
from .acquisition import api as acquisition_api
from .acquisition import ledger as acquisition_ledger
from .acquisition import openreview as openreview_api
from .acquisition import policy as acquisition_policy
from .acquisition import provider as acquisition_provider
from .acquisition import transfer as acquisition_transfer
from .acquisition import withdrawals as acquisition_withdrawals
from .config import Config, load_config
from .export import cli as export_cli
from .library import Library, LibraryError, unix_uid
from .ragflow import RagflowError
from .retrieval import read_paper, search_local, similar_papers
from .security import redact
from .worker import Worker

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Agent-native research library: shared paper archive + search.",
)
_state: dict[str, Any] = {"json": False, "config": None}
app.add_typer(export_cli.app, name="export", help="ARS Material Passport and BibTeX export.")
annotation_app = typer.Typer(
    no_args_is_help=True, help="Model-written paper notes (generated, not evidence)."
)
app.add_typer(annotation_app, name="annotation")
novelty_app = typer.Typer(
    no_args_is_help=True, help="Records of a novelty check: state, exports, verification, import."
)
app.add_typer(novelty_app, name="novelty")
dossier_app = typer.Typer(
    no_args_is_help=True,
    help="Domain dossiers: agent-written problem inventories and surveys, with checked citations.",
)
app.add_typer(dossier_app, name="dossier")
native_app = typer.Typer(
    no_args_is_help=True,
    help="Native PDF text: the local, index-independent text of archived PDFs (operator steps).",
)
app.add_typer(native_app, name="native")
index_app = typer.Typer(no_args_is_help=True, help="The local search index (derived data).")
app.add_typer(index_app, name="search-index")
review_app = typer.Typer(
    no_args_is_help=True, help="Review records bound to the exact inputs a reviewer saw."
)
app.add_typer(review_app, name="review")
refresh_app = typer.Typer(
    no_args_is_help=True,
    help="Refreshing a domain's confirmed pair: a read-only plan of searches to run again.",
)
app.add_typer(refresh_app, name="refresh")
JsonOpt = Annotated[bool, typer.Option("--json", help="Machine-readable JSON output.")]
ModeOpt = Annotated[
    str,
    typer.Option(
        "--evidence-mode",
        help="local_only: check quotes against native PDF text and text snapshots, never contact "
        "RAGFlow (a draft check); available_index: also read the parsed index of indexed versions",
    ),
]


@app.callback()
def _main(
    ctx: typer.Context,
    config: Annotated[Path | None, typer.Option("--config", help="config.yaml")] = None,
    verbose: Annotated[bool, typer.Option("--verbose")] = False,
) -> None:
    try:
        unix_uid()
    except LibraryError as exc:
        _fail(exc, False)
    _state["config"] = ctx.obj = config
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


def _lib() -> Library:
    cfg: Config = load_config(_state["config"])
    return Library(cfg)


def _emit(obj: Any, as_json: bool, human: str | None = None) -> None:
    if as_json or human is None:
        typer.echo(json.dumps(obj, indent=None if as_json else 2, default=str, ensure_ascii=False))
    else:
        typer.echo(human)


def _fail(e: Exception, as_json: bool, code: str = "error") -> None:
    if isinstance(e, LibraryError):
        code, msg = e.code, e.message
    elif isinstance(e, RagflowError):
        code, msg = "ragflow_error", str(e)
    else:
        msg = f"{type(e).__name__}: {e}"
    msg = redact(msg)
    if as_json:
        typer.echo(json.dumps({"error": {"code": code, "message": msg}}), err=True)
    else:
        typer.echo(f"error [{code}]: {msg}", err=True)
    raise typer.Exit(1)


def _guard(fn):  # type: ignore[no-untyped-def]
    def wrapper(*a: Any, **kw: Any) -> Any:
        try:
            return fn(*a, **kw)
        except typer.Exit:
            raise
        except Exception as e:  # noqa: BLE001
            _fail(e, bool(kw.get("json_out")))

    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    import functools

    return functools.wraps(fn)(wrapper)


@dossier_app.command("working")
@_guard
def working_command(action: str, request: Path) -> None:
    """Run select, plan, freeze or validate with a JSON request matching the MCP schema."""
    from . import working as w

    actions: dict[str, tuple[type[w.Selection], Any]] = {
        "select": (w.Selection, w.inspect),
        "plan": (w.Brief, w.inspect),
        "freeze": (w.Brief, w.freeze),
        "validate": (w.Validation, w.validate),
    }
    if action not in actions:
        raise typer.BadParameter("unknown action")
    cls, fn = actions[action]
    _emit(fn(_lib(), cls.model_validate_json(request.read_bytes())), True)


@app.command()
@_guard
def doctor(json_out: JsonOpt = False) -> None:
    """Check registry, archive, disk, embedding model, RAGFlow, dataset fingerprint, queue."""
    r = service.doctor(_lib())
    human = "\n".join(f"[{c['level']:<4}] {c['check']}: {c['detail']}" for c in r["checks"])
    _emit(r, json_out, human + f"\noverall: {r['status']}")
    if r["status"] == "fail":
        raise typer.Exit(1)


@app.command()
@_guard
def search(
    query: str,
    top_k: int = 10,
    level: str = "passage",
    project: Annotated[str | None, typer.Option(help="restrict search to a project")] = None,
    source_kind: Annotated[
        str | None, typer.Option(help="paper | blog | repo_doc | web_doc")
    ] = None,
    local_only: Annotated[
        bool,
        typer.Option(
            "--local-only",
            help="lexical search of the local indexes only; never contacts RAGFlow or the "
            "embedding service",
        ),
    ] = False,
    json_out: JsonOpt = False,
) -> None:
    """Search the local library. A hit is a lead: read the paper before relying on it."""
    filters = {
        key: value for key, value in (("project", project), ("source_kind", source_kind)) if value
    }
    out = {
        "local": search_local(
            _lib(), query, top_k=top_k, level=level, filters=filters, local_only=local_only
        )
    }
    lines: list[str] = []
    for r in (out.get("local") or {}).get("results", []):
        loc = f"p.{r['page']}" if r.get("page") else "p.?"
        if "matches" in r:
            lines.append(f"{r['score']:.4f} {r.get('title') or r['paper_id']}")
            continue
        lines.append(
            f"{r['score']:.4f} [{r.get('title') or r['paper_id'][:8]}] {loc}: {r['text'][:110]!r}"
        )
    _emit(out, json_out, "\n".join(lines) or "(no results)")


@app.command()
@_guard
def similar(
    paper_id: Annotated[str, typer.Argument(help="a paper id or identifier")],
    top_k: int = 10,
    project: Annotated[str | None, typer.Option(help="restrict to a project")] = None,
    json_out: JsonOpt = False,
) -> None:
    """Papers in the library closest to one paper by title and abstract."""
    out = similar_papers(_lib(), paper_id, top_k=top_k, filters={"project": project})
    lines = [f"{r['score']:.4f} {r.get('title') or r['paper_id']}" for r in out["results"]]
    _emit(out, json_out, "\n".join(lines) or "(no results)")


@index_app.command("sync")
@_guard
def search_index_sync(
    rebuild: Annotated[
        bool, typer.Option("--rebuild", help="clear the index first, then build it again")
    ] = False,
    json_out: JsonOpt = False,
) -> None:
    """Bring the local search index up to date: titles and abstracts (with their vectors), the
    chunks of indexed documents and the native text of the other PDFs. A running worker does the
    same while idle."""
    from . import search_index

    out = search_index.sync(_lib(), rebuild=rebuild)
    _emit(out, json_out, json.dumps(out, ensure_ascii=False))
    if search_index.failed(out):  # see the report: unavailable, damaged, refused or failed parts
        raise typer.Exit(1)


@index_app.command("status")
@_guard
def search_index_status(json_out: JsonOpt = False) -> None:
    """How many rows the local search index holds against the library's papers and documents."""
    from . import search_index

    out = search_index.status(_lib())
    _emit(out, json_out, json.dumps(out, ensure_ascii=False))


@app.command("import")
@_guard
def import_cmd(
    path: str, project: str = "default", title: str | None = None, json_out: JsonOpt = False
) -> None:
    """Import a local PDF from an approved import directory."""
    _emit(service.import_pdf(_lib(), path, project=project, title=title), json_out)


@app.command()
@_guard
def status(job_or_version_id: str, json_out: JsonOpt = False) -> None:
    """Show job / version / index state."""
    _emit(service.status(_lib(), job_or_version_id), json_out)


@app.command()
@_guard
def retry(
    job_id: str,
    force: Annotated[
        bool, typer.Option(help="also restart an index job stuck waiting (retry_wait)")
    ] = False,
    json_out: JsonOpt = False,
) -> None:
    """Requeue a permanently failed job (after fixing the cause)."""
    _emit(service.retry_job(_lib(), job_id, force=force), json_out)


@app.command()
@_guard
def get(id_or_alias: str, json_out: JsonOpt = False) -> None:
    """Canonical metadata, versions, index and observation summary for a paper."""
    _emit(service.get_paper(_lib(), id_or_alias), json_out)


@app.command()
@_guard
def read(
    paper_id: str,
    version: str | None = None,
    page: int | None = None,
    max_chars: int = 8000,
    offset: int = 0,
    section: str | None = None,
    line_start: int | None = None,
    line_end: int | None = None,
    agent: str | None = None,
    project: str = "default",
    source: Annotated[
        str,
        typer.Option(help="auto | native (pinned PDF, local text only) | index (that version)"),
    ] = "auto",
    outline: Annotated[
        bool,
        typer.Option(
            "--outline",
            help="headings and figure/table captions per page (needs --version; not a read)",
        ),
    ] = False,
    json_out: JsonOpt = False,
) -> None:
    """Bounded text of a paper (records an honest read observation), or its outline."""
    r = read_paper(
        _lib(),
        paper_id,
        version_id=version,
        page=page,
        max_chars=max_chars,
        offset=offset,
        section=section,
        line_start=line_start,
        line_end=line_end,
        agent=agent,
        project=project,
        source=source,
        outline=outline,
    )
    if outline:
        _emit(r, json_out, _outline_text(r))
        return
    _emit(r, json_out, (r.get("text") or r.get("note") or "") + f"\n[scope={r['read_scope']}]")


def _outline_text(r: dict[str, Any]) -> str:
    if r.get("outline") is None:
        return f"{r.get('note') or ''}\n[scope={r['read_scope']}]"
    by_page = "page_count" in r["coverage"]
    rows = []
    for e in r["outline"]:
        tag = f"p.{e['page']}" if by_page else f"L{e['line']}"
        rows += [f"{tag}  {h}" for h in e["headings"]]
        rows += [f"{tag}  {c['text']}" for c in e["captions"]]
        if e.get("more"):
            rows.append(f"{tag}  (+{e['more']} more)")
    cov = r["coverage"]
    tail = (
        "pages are physical: read one with --source native --page <n>"
        if by_page
        else "read lines with --line-start <n> --line-end <m>"
    )
    nxt = cov.get("next_page" if by_page else "next_line")
    if nxt:
        tail += f"; continue the outline with {'--page' if by_page else '--line-start'} {nxt}"
    if cov.get("unexamined_from"):
        unit = "p." if by_page else "L"
        tail += f"; not examined from {unit}{cov['unexamined_from']} on ({cov['limit']} limit)"
    return "\n".join([*rows, f"[outline: navigation only, nothing recorded as read; {tail}]"])


@app.command("record-access")
@_guard
def record_access(
    event_id: str,
    identifier: str,
    action: str,
    scope: str = "unknown",
    locator: str | None = None,
    project: str = "default",
    task_id: str | None = None,
    agent: str | None = None,
    source_url: str | None = None,
    json_out: JsonOpt = False,
) -> None:
    """Idempotently record that a paper was discovered/fetched/read/cited."""
    _emit(
        service.record_access(
            _lib(),
            event_id=event_id,
            identifier=identifier,
            action=action,
            scope=scope,
            locator=locator,
            project=project,
            task_id=task_id,
            agent=agent,
            source_url=source_url,
        ),
        json_out,
    )


@app.command("reconcile")
@_guard
def reconcile(
    report_file: Annotated[Path, typer.Argument(help="agent report or bibliography (text)")],
    agent: str = "unknown",
    task_id: str | None = None,
    project: str = "default",
    json_out: JsonOpt = False,
) -> None:
    """Record 'cited' observations for identifiers found in a task report (scope stays unknown)."""
    from . import capture

    text = report_file.read_text(encoding="utf-8", errors="replace")
    _emit(
        capture.reconcile_report(_lib(), text, agent=agent, task_id=task_id, project=project),
        json_out,
    )


@app.command("verify-archive")
@_guard
def verify_archive_cmd(json_out: JsonOpt = False) -> None:
    """Re-hash every archived PDF against the registry (read-only)."""
    from . import maintenance

    r = maintenance.verify_archive(_lib())
    _emit(r, json_out)
    if not r["ok"]:
        raise typer.Exit(1)


@app.command()
@_guard
def backup(
    dest: Annotated[Path | None, typer.Argument(help="defaults to library.backup_dir")] = None,
    include_archive: Annotated[bool, typer.Option(help="also copy archived PDFs")] = False,
    include_native: Annotated[
        bool,
        typer.Option(
            help="include native cache with --include-archive; stop workers and writers first"
        ),
    ] = False,
    keep: Annotated[
        int | None,
        typer.Option(
            help="then delete each older backup of this kind of which N newer ones hold everything"
        ),
    ] = None,
    json_out: JsonOpt = False,
) -> None:
    """Consistent registry snapshot + metadata (+ archive). Never overwrites; no secrets. Exits 1
    when the registry or an original is damaged. --keep concerns only backups of the kind just made,
    with or without the archive, and never deletes the only backup of an original. It takes the newer
    ones as they were found when they were made, and does not read all of them again."""
    from . import maintenance

    lib = _lib()
    dest = dest or lib.cfg.library.backup_dir
    if dest is None:
        raise ValueError("Provide a destination or set library.backup_dir")
    r = maintenance.backup(
        lib,
        dest.expanduser(),
        include_archive=include_archive,
        include_native=include_native,
        keep=keep,
    )
    _emit(r, json_out)
    if not r["ok"]:
        raise typer.Exit(1)


@app.command()
@_guard
def restore(
    source: Annotated[Path, typer.Argument(help="a backup directory")],
    home: Annotated[Path, typer.Option(help="target library home (absent or empty)")],
    json_out: JsonOpt = False,
) -> None:
    """Restore a backup into an absent or empty library home. It is built next to that directory,
    so the parent must be writable and have room for it."""
    from . import maintenance

    _emit(maintenance.restore(source, home), json_out)


@app.command("upgrade-registry")
@_guard
def upgrade_registry(
    library_id: Annotated[
        str, typer.Argument(help="which library this is, from the operator's own records")
    ],
    backup: Annotated[
        Path | None,
        typer.Option(help="directory for the copy; defaults to library.backup_dir"),
    ] = None,
    json_out: JsonOpt = False,
) -> None:
    """Give an existing registry the schema of this release, after a copy of it (library owner
    only). Stop the worker, the hosts and the agents first: programs of the previous release cannot
    write any more. Nothing else changes the schema of a registry; every other command refuses it."""
    from . import maintenance

    cfg = load_config(_state["config"])
    dest = backup or cfg.library.backup_dir
    if dest is None:
        raise ValueError("Provide --backup or set library.backup_dir")
    _emit(maintenance.upgrade_registry(cfg, library_id, dest.expanduser()), json_out)


@app.command()
@_guard
def relocate(
    new_home: Annotated[
        Path | None, typer.Argument(help="the new library home (absent or empty)")
    ] = None,
    cancel: Annotated[bool, typer.Option(help="clear the mark of an interrupted move")] = False,
    json_out: JsonOpt = False,
) -> None:
    """Move this library to NEW_HOME: running processes stop writing to the old home, the
    registry, archive, metadata and native cache are copied, the old home is marked as moved.
    Stop workers and writers first. Edits neither the config file nor the RAGFlow dataset."""
    from . import maintenance

    if new_home is None and not cancel:
        raise LibraryError("invalid_argument", "give NEW_HOME, or --cancel")
    out = maintenance.relocate(_lib(), new_home or Path("."), cancel=cancel)
    human = (
        f"cancelled the move to {out['cancelled']}"
        if cancel
        else "\n".join(
            [f"moved {out['moved_from']} -> {out['moved_to']} ({out['archived_pdfs']} PDFs)"]
            + [f"next: {x}" for x in out["next"]]
            + (
                [f"left in the old home: {', '.join(out['left_in_old_home'])}"]
                if out["left_in_old_home"]
                else []
            )
        )
    )
    _emit(out, json_out, human)


@app.command("index-progress")
@_guard
def index_progress(json_out: JsonOpt = False) -> None:
    """Count archived PDF versions by primary semantic index state, without contacting services."""
    from collections import Counter

    lib = _lib()
    with lib.registry.read() as c:
        ids = [
            r[0]
            for r in c.execute(
                "SELECT version_id FROM versions WHERE digest IS NOT NULL AND media_type='application/pdf'"
            )
        ]
    facts = service.index_facts(lib, ids)
    counts = Counter(
        f["job_state"] if f["stage"] == "in_progress" else f["stage"] for f in facts.values()
    )
    _emit(
        {
            "dataset": lib.cfg.ragflow.primary_dataset,
            "enabled": lib.cfg.ragflow.enabled,
            "archived_pdfs": len(facts),
            "states": dict(counts),
        },
        json_out,
    )


@app.command()
@_guard
def reindex(
    dataset: Annotated[str | None, typer.Option(help="default: configured primary dataset")] = None,
    limit: Annotated[
        int | None,
        typer.Option(help="window of N papers at a time: the oldest N still missing (staging)"),
    ] = None,
    retry_failed: Annotated[
        bool, typer.Option(help="also retry papers whose last index job failed for good")
    ] = False,
    json_out: JsonOpt = False,
) -> None:
    """Queue indexing of every archived paper missing from a dataset (rebuild from archive)."""
    from . import maintenance

    _emit(maintenance.reindex(_lib(), dataset, limit=limit, retry_failed=retry_failed), json_out)


@annotation_app.command("save")
@_guard
def annotation_save(
    paper_id: str,
    kind: Annotated[str, typer.Option(help="summary")] = "summary",
    basis: Annotated[str, typer.Option(help="fulltext | abstract | metadata_only")] = "fulltext",
    model: Annotated[str, typer.Option(help="model id of the author")] = "",
    content_file: Annotated[
        str, typer.Option(help="JSON file with the note content, or - for stdin")
    ] = "-",
    version: Annotated[str | None, typer.Option("--version")] = None,
    basis_detail: str | None = None,
    agent: str | None = None,
    skill: str | None = None,
    project: str = "default",
    task_id: str | None = None,
    json_out: JsonOpt = False,
) -> None:
    """Store a note (JSON content from a file or stdin). Same rules as the MCP tool."""
    from . import annotations

    raw = (
        sys.stdin.read() if content_file == "-" else Path(content_file).read_text(encoding="utf-8")
    )
    try:
        content = json.loads(raw)
    except ValueError as e:
        raise LibraryError("content_invalid", f"content is not valid JSON: {e}") from None
    _emit(
        annotations.save_annotation(
            _lib(),
            paper_id=paper_id,
            kind=kind,
            content=content,
            basis=basis,
            model=model,
            version_id=version,
            basis_detail=basis_detail,
            agent=agent,
            skill=skill,
            project=project,
            task_id=task_id,
        ),
        json_out,
    )


@annotation_app.command("search")
@_guard
def annotation_search(
    query: str,
    kind: str | None = None,
    basis: str | None = None,
    project: str | None = None,
    limit: int = 20,
    json_out: JsonOpt = False,
) -> None:
    """Keyword search over saved notes."""
    from . import annotations

    _emit(
        annotations.search_annotations(
            _lib(), query, kind=kind, basis=basis, project=project, limit=limit
        ),
        json_out,
    )


def _novelty_project(project: str | None) -> str:

    return project or "default"


ProposalOpt = Annotated[
    str | None, typer.Option("--proposal-id", help='one proposal of the project (default: "")')
]


@app.command()
@_guard
def audit(
    files: Annotated[list[Path], typer.Argument(help="Markdown files to audit")],
    project: Annotated[
        str | None, typer.Option(help="report the read scope recorded for this project")
    ] = None,
    strict: Annotated[
        bool,
        typer.Option(
            help="exit 1 on an unresolved identifier, a reference without identifier, a "
            "different title or a quote not found"
        ),
    ] = False,
    all_: Annotated[bool, typer.Option("--all", help="list every reference and quote")] = False,
    evidence_mode: ModeOpt = "available_index",
    checkpoint: Annotated[
        bool,
        typer.Option(
            help="the strict review checkpoint: read the complete same-version index of every "
            "quoted indexed version within one 30 s deadline; an index that cannot be read makes "
            "it incomplete (a strict problem). Implies --strict and available_index"
        ),
    ] = False,
    json_out: JsonOpt = False,
) -> None:
    """Check the citations and quotes of agent-written documents against the library: facts,
    no grades. A local_only audit is draft_only: it can leave a misquote pending, never clear it."""
    from . import audit as audit_mod

    if checkpoint and evidence_mode != "available_index":
        raise LibraryError("invalid_argument", "--checkpoint needs --evidence-mode available_index")
    strict = strict or checkpoint
    out = audit_mod.audit_files(
        _lib(), files, project=project, evidence_mode=evidence_mode, checkpoint=checkpoint
    )
    lines: list[str] = []
    if out["draft_only"]:
        lines.append("draft only (local_only): no index was read; this is no clearance")
    for f in out["files"]:
        s = f["summary"]
        if checkpoint:
            ck = s["checkpoint"]
            lines.append(
                f"{f['file']}: checkpoint {'complete' if ck['complete'] else 'INCOMPLETE'} "
                f"({ck['index_reads']} index reads); digest {f['digest']}"
            )
        lines.append(
            f"{f['file']}: {s['identifiers']} identifiers ({s['unresolved']} unresolved, "
            f"{s['papers_archived']} archived, {s['papers_indexed']} indexed); "
            f"{s['reference_lines']} reference lines {s['references']}; titles {s['titles']}; "
            f"first authors {s['first_authors']}; quotes {s['quotes']}; "
            f"{s['web_links']} web links (not verifiable)"
        )
        if "read_scopes" in s:
            lines.append(f"  read scope ({project}): {s['read_scopes']}")
        for pr in f["problems"]:
            extra = {k: v for k, v in pr.items() if k not in ("kind", "line", "strict")}
            mark = "!" if pr["strict"] else "-"
            lines.append(
                f"  {mark} line {pr['line']}: {pr['kind']} {json.dumps(extra, ensure_ascii=False)}"
            )
        if all_:
            for r in f["references"]:
                lines.append(
                    f"  ref line {r['line']} {r.get('identifier') or r['kind']}: title="
                    f"{r.get('title')} author={r.get('first_author')} year_diff={r.get('year_diff')}"
                )
            for q in f["quotes"]:
                d = q.get("detail") or {}
                why = d.get("against") or d.get("reason")  # e.g. stored abstract, parse_failed
                src = d.get("source")
                lines.append(
                    f"  quote line {q['line']} {q['selector']} p.{q['page']}: {q['state']}"
                    + (f" ({why})" if why else "")
                    + (f" [{src} text]" if src and src != "abstract" else "")
                )
            for u in f["web_links"]:
                lines.append(f"  web (not verifiable): {u}")
    _emit(out, json_out, "\n".join(lines))
    if strict and out["strict_problems"]:
        raise typer.Exit(1)


@novelty_app.command("state")
@_guard
def novelty_state(
    project: Annotated[str | None, typer.Option(help="project label (default: default)")] = None,
    proposal_id: ProposalOpt = None,
    evidence_mode: ModeOpt = "available_index",
    json_out: JsonOpt = False,
) -> None:
    """Claims, evidence flags, queries run and judgements of one proposal of a project."""
    from . import novelty

    st = novelty.get_novelty_state(
        _lib(), _novelty_project(project), proposal_id, evidence_mode=evidence_mode
    )
    human = (
        f"project {st['project']}, proposal {st['proposal_id'] or '(default)'}: "
        f"{len(st['claims'])} claims, {len(st['evidence'])} evidence rows, "
        f"{len(st['queries'])} queries, {len(st['assessments'])} assessments, "
        f"{len(st['reviews'])} reviews"
    )
    if len(st["proposals"]) > 1:
        human += "\nproposals: " + ", ".join(
            f"{p['proposal_id'] or '(default)'} ({p['claims']} claims, review {p['review'] or '-'})"
            for p in st["proposals"]
        )
    _emit(st, json_out, human)


@novelty_app.command("packet")
@_guard
def novelty_packet(
    project: Annotated[str | None, typer.Option()] = None,
    claim: Annotated[list[str] | None, typer.Option(help="limit to these claims")] = None,
    proposal: Annotated[
        bool, typer.Option(help="include the proposal text (leave it out: --no-proposal)")
    ] = True,
    proposal_id: ProposalOpt = None,
    evidence_mode: ModeOpt = "available_index",
    json_out: JsonOpt = False,
) -> None:
    """The independent reviewer's material for one proposal (no verdicts, no model-written notes).
    Giving it to another provider's model sends it to that provider."""
    from . import novelty

    out = novelty.export_review_packet(
        _lib(),
        _novelty_project(project),
        claim,
        include_proposal=proposal,
        proposal_id=proposal_id,
        evidence_mode=evidence_mode,
    )
    _emit(out, json_out, out["text"])


@novelty_app.command("report")
@_guard
def novelty_report(
    project: Annotated[str | None, typer.Option()] = None,
    proposal_id: ProposalOpt = None,
    evidence_mode: ModeOpt = "available_index",
    json_out: JsonOpt = False,
) -> None:
    """Draft of the verdict table and the coverage block (every proposal, or --proposal-id)."""
    from . import novelty

    out = novelty.export_novelty_report(
        _lib(), _novelty_project(project), proposal_id, evidence_mode=evidence_mode
    )
    _emit(out, json_out, out["text"])


@novelty_app.command("verify")
@_guard
def novelty_verify(
    project: Annotated[str | None, typer.Option(help="default: all projects")] = None,
    evidence_mode: ModeOpt = "available_index",
    not_found: Annotated[
        bool,
        typer.Option(
            "--not-found",
            help="also re-check full-text rows the index did not contain (only a match changes them)",
        ),
    ] = False,
    limit: Annotated[
        int | None, typer.Option(help="check at most this many rows (default: all)")
    ] = None,
    after: Annotated[str | None, typer.Option(help="continue after this next_after value")] = None,
    json_out: JsonOpt = False,
) -> None:
    """Re-check evidence quotes that are still pending against the native text and the index
    (every candidate row, in batches; with --limit, print next_after to continue)."""
    from . import novelty

    _emit(
        novelty.verify_pending(
            _lib(),
            project=project,
            evidence_mode=evidence_mode,
            states=("pending", "not_found") if not_found else ("pending",),
            limit=limit,
            after=after,
        ),
        json_out,
    )


@app.command()
@_guard
def worker(
    once: Annotated[bool, typer.Option(help="process due jobs then exit")] = False,
    type_: Annotated[
        list[str] | None,
        typer.Option(
            "--type",
            help="run only these job types (repeatable). The local lane: --type survey_import "
            "--type native_extract; the index lane: --type index",
        ),
    ] = None,
    json_out: JsonOpt = False,
) -> None:
    """Run the durable job worker (single process). With --type it leases only those job types;
    without it, it runs every type, imports and native extraction first (bounded fairness)."""
    w = Worker(_lib(), types=type_)
    if once:
        n = 0
        while w.run_once():
            n += 1
        _emit({"processed": n}, json_out)
        return
    w.run_forever()


# -- dossiers (ADR 0011 D8) -----------------------------------------------------------------------
KindOpt = Annotated[str, typer.Option("--kind", help="problem_inventory | survey")]
RevOpt = Annotated[str, typer.Option("--revision", help="latest | confirmed | a number")]


@dossier_app.command("save")
@_guard
def dossier_save(
    label: Annotated[str, typer.Argument(help="domain label, e.g. domain-b.video-world-models")],
    kind: KindOpt,
    file: Annotated[Path, typer.Option("--file", help="the Markdown text")],
    cutoff: Annotated[str, typer.Option("--cutoff", help="search cut-off date YYYY-MM-DD")],
    confirmed: Annotated[
        bool, typer.Option(help="declare that the owner confirmed this revision")
    ] = False,
    note: Annotated[str | None, typer.Option()] = None,
    agent: Annotated[str | None, typer.Option()] = None,
    model: Annotated[str | None, typer.Option()] = None,
    project: Annotated[str, typer.Option(help="project of the run that wrote it")] = "default",
    task_id: Annotated[str | None, typer.Option("--task-id")] = None,
    strict: Annotated[
        bool, typer.Option(help="refuse to save when the strict audit fails")
    ] = False,
    evidence_mode: ModeOpt = "available_index",
    checkpoint: Annotated[
        bool,
        typer.Option(
            help="run the strict available_index checkpoint (bounded, complete same-version "
            "indexes); required with --confirmed"
        ),
    ] = False,
    base_survey: Annotated[
        str | None,
        typer.Option(
            "--base-survey",
            help="REVISION:DIGEST of the survey a problem inventory is derived from (required "
            "for an inventory)",
        ),
    ] = None,
    expected_latest: Annotated[
        int | None,
        typer.Option(
            "--expected-latest",
            help="required for team appends: latest revision of this kind (0: none yet)",
        ),
    ] = None,
    review_id: Annotated[
        str | None,
        typer.Option("--review-id", help="link the new revision to this review record"),
    ] = None,
    json_out: JsonOpt = False,
) -> None:
    """Store a new revision (the audit runs first and is kept with it)."""
    from . import dossiers

    out = dossiers.save_dossier(
        _lib(),
        label,
        kind,
        file.read_text(encoding="utf-8"),
        cutoff_date=cutoff,
        confirmed=confirmed,
        note=note,
        agent=agent,
        model=model,
        project=project,
        task_id=task_id,
        strict=strict,
        evidence_mode=evidence_mode,
        checkpoint=checkpoint,
        base_survey=base_survey,
        expected_latest=expected_latest,
        review_id=review_id,
    )
    human = (
        f"{out['label']} {out['kind']} revision {out['revision']} digest {out['digest']}"
        + (" (unchanged: the stored revision)" if out["duplicate"] else "")
        + (
            f"; base survey revision {out['base_survey']['revision']}"
            if out.get("base_survey")
            else ""
        )
        + (f"; audit {out['audit']}" if "audit" in out else "")
    )
    _emit(out, json_out, human)


@dossier_app.command("save-pair")
@_guard
def dossier_save_pair(
    label: Annotated[str, typer.Argument(help="domain label, e.g. domain-b.video-world-models")],
    survey: Annotated[Path, typer.Option("--survey", help="the survey Markdown")],
    inventory: Annotated[
        Path,
        typer.Option(
            "--inventory",
            help="the problem inventory Markdown; it names its survey in one line "
            "'Base survey: <label> <survey digest>'",
        ),
    ],
    cutoff: Annotated[str, typer.Option("--cutoff", help="search cut-off date YYYY-MM-DD")],
    expected_survey: Annotated[
        int, typer.Option("--expected-survey", help="the latest survey revision you read (0: none)")
    ],
    expected_inventory: Annotated[
        int,
        typer.Option(
            "--expected-inventory", help="the latest inventory revision you read (0: none)"
        ),
    ],
    note: Annotated[str | None, typer.Option()] = None,
    agent: Annotated[str | None, typer.Option()] = None,
    model: Annotated[str | None, typer.Option()] = None,
    project: Annotated[str, typer.Option(help="project of the run that wrote it")] = "default",
    task_id: Annotated[str | None, typer.Option("--task-id")] = None,
    strict: Annotated[bool, typer.Option(help="refuse to save when a strict audit fails")] = False,
    evidence_mode: ModeOpt = "available_index",
    checkpoint: Annotated[
        bool,
        typer.Option(help="run the strict available_index checkpoint on both texts (one deadline)"),
    ] = False,
    review_id: Annotated[
        str | None,
        typer.Option("--review-id", help="link both revisions to this review record"),
    ] = None,
    json_out: JsonOpt = False,
) -> None:
    """Store an unconfirmed survey and its problem inventory together: both revisions or
    neither. Rerunning the same command after an interruption returns the stored pair.
    Confirmation stays two `dossier save --confirmed` calls."""
    from . import dossiers

    out = dossiers.save_pair(
        _lib(),
        label,
        survey.read_text(encoding="utf-8"),  # strict UTF-8, universal newlines (as `save`)
        inventory.read_text(encoding="utf-8"),
        cutoff_date=cutoff,
        expected_survey=expected_survey,
        expected_inventory=expected_inventory,
        note=note,
        agent=agent,
        model=model,
        project=project,
        task_id=task_id,
        strict=strict,
        evidence_mode=evidence_mode,
        checkpoint=checkpoint,
        review_id=review_id,
    )
    s, i = out["survey"], out["inventory"]
    human = (
        f"{out['label']} survey revision {s['revision']}"
        + (" (reused)" if s["reused"] else "")
        + f", problem_inventory revision {i['revision']} pinned to it; {out['pair_state']}"
        + (" (unchanged: the stored pair)" if out["duplicate"] else "")
    )
    _emit(out, json_out, human)


@dossier_app.command("show")
@_guard
def dossier_show(
    label: str,
    kind: KindOpt,
    revision: RevOpt = "latest",
    evidence_mode: ModeOpt = "available_index",
    json_out: JsonOpt = False,
) -> None:
    """Metadata, audit (at save time and now), ledger summary and staleness of a revision."""
    from . import dossiers

    out = dossiers.get_dossier(
        _lib(), label, kind, revision, with_text=False, evidence_mode=evidence_mode
    )
    st = out["staleness"]
    lines = [
        f"{out['label']} {out['kind']} revision {out['revision']}"
        f"{' (confirmed)' if out['confirmed'] else ''}, cut-off {out['cutoff_date']} "
        f"({st['days_since_cutoff']} days ago), saved {out['created_at']}, digest {out['digest']}",
        f"audit now: {out['audit_now']}",
        f"papers published after the cut-off seen under the label: "
        f"{st['papers_published_after_cutoff']}; cited papers with a newer version: "
        f"{len(st['cited_papers_with_newer_version'])}",
    ]
    if "pair_state" in out:
        b = out["base_survey"]
        lines.append(
            f"pair: {out['pair_state']}"
            + (f" (survey revision {b['revision']} digest {b['digest']})" if b else "")
        )
    lines.append(f"review: {out['reviews']['state']}")
    lines += [f"  ! line {p['line']}: {p['kind']}" for p in out["problems_now"] if p["strict"]]
    _emit(out, json_out, "\n".join(lines))


@dossier_app.command("export")
@_guard
def dossier_export(
    label: str,
    kind: KindOpt,
    revision: RevOpt = "latest",
    out: Annotated[Path | None, typer.Option("--out", help="write here instead of stdout")] = None,
) -> None:
    """The Markdown text of a revision."""
    from . import dossiers

    text = dossiers.dossier_text(_lib(), label, kind, revision)
    if out is None:
        typer.echo(text, nl=False)
    else:
        out.write_text(text, encoding="utf-8")


@dossier_app.command("diff")
@_guard
def dossier_diff(
    label: str,
    kind: KindOpt,
    a: Annotated[str, typer.Argument(help="older revision")],
    b: Annotated[str, typer.Argument(help="newer revision")] = "latest",
) -> None:
    """Unified diff between two revisions."""
    from . import dossiers

    typer.echo(dossiers.diff_dossier(_lib(), label, kind, a, b), nl=False)


@dossier_app.command("list")
@_guard
def dossier_list(
    prefix: Annotated[str | None, typer.Option(help="label prefix, e.g. domain-b.")] = None,
    json_out: JsonOpt = False,
) -> None:
    """Labels and kinds with their latest and latest confirmed revisions."""
    from . import dossiers

    out = dossiers.list_dossiers(_lib(), prefix)
    lines = [
        f"{d['label']} {d['kind']}: latest {d['latest']['revision']} (cut-off "
        f"{d['latest']['cutoff_date']}), confirmed "
        + (
            f"{d['confirmed']['revision']} (cut-off {d['confirmed']['cutoff_date']})"
            if d["confirmed"]
            else "none"
        )
        for d in out["dossiers"]
    ]
    seen: set[str] = set()
    for d in out["dossiers"]:
        if d["label"] in seen:
            continue
        seen.add(d["label"])
        pair = d["latest_confirmed_pair"]
        lines.append(
            f"{d['label']} latest confirmed pair: "
            + (
                f"survey {pair['survey']['revision']} + inventory {pair['inventory']['revision']}"
                if pair
                else "none"
            )
        )
    _emit(out, json_out, "\n".join(lines) or "(no dossiers)")


# -- native text --------------------------------------------------------------------------------
@native_app.command("backfill")
@_guard
def native_backfill(
    limit: Annotated[int | None, typer.Option(help="queue at most this many versions")] = None,
    retry_failed: Annotated[
        bool, typer.Option("--retry-failed", help="requeue terminal failures of this build")
    ] = False,
    version: Annotated[
        list[str] | None, typer.Option("--version", help="only these version ids (repeatable)")
    ] = None,
    json_out: JsonOpt = False,
) -> None:
    """Queue native extraction for archived PDFs without current native text (resumable: run it
    again to continue; a worker running native_extract does the work)."""
    from . import native_text

    lib = _lib()
    out = native_text.backfill(lib, limit=limit, retry_failed=retry_failed, version_ids=version)
    _emit(out, json_out, json.dumps(out, ensure_ascii=False))


@native_app.command("status")
@_guard
def native_status(
    version_id: Annotated[str, typer.Argument(help="a version id")],
    json_out: JsonOpt = False,
) -> None:
    """Native-text state of one archived version."""
    from . import native_text

    lib = _lib()
    v = lib.registry.get_version(version_id)
    if v is None:
        raise LibraryError("not_found", f"unknown version {version_id}")
    out = native_text.status(lib, v)
    _emit(out, json_out, json.dumps(out, ensure_ascii=False))


@native_app.command("revoke")
@_guard
def native_revoke(
    digest: Annotated[str, typer.Argument(help="the BLAKE2b digest of the archived PDF")],
    json_out: JsonOpt = False,
) -> None:
    """Withdraw the cached native text of a digest (kept aside, never served again; backfill
    extracts it anew). Verified evidence keeps its stored provenance."""
    from . import native_text

    out = native_text.revoke(_lib(), digest)
    _emit(out, json_out, json.dumps(out, ensure_ascii=False))


# -- refresh ------------------------------------------------------------------------------------
@refresh_app.command("plan")
@_guard
def refresh_plan(
    label: Annotated[str, typer.Argument(help="domain label of the confirmed pair")],
    run: Annotated[str, typer.Option("--run", help="the new run id (one segment)")],
    cutoff: Annotated[str, typer.Option("--cutoff", help="the new cut-off date YYYY-MM-DD")],
    project: Annotated[
        str | None, typer.Option(help="receipt project (default: the confirmed survey's)")
    ] = None,
    from_run: Annotated[
        list[str] | None,
        typer.Option(
            "--from-run", help="also a base run (repeatable; for pairs saved without task ids)"
        ),
    ] = None,
    out: Annotated[
        Path | None, typer.Option("--out", help="also write the plan to this file")
    ] = None,
    json_out: JsonOpt = False,
) -> None:
    """Which searches a refresh must run again (replay over the new interval, retry failures
    over their original windows), as receipt templates for the new run, and which cited arXiv
    papers to check for newer versions. Read-only: writes nothing, contacts nothing."""
    from . import refresh

    result = refresh.plan(
        _lib(), label, run=run, cutoff_date=cutoff, project=project, from_runs=from_run
    )
    if out is not None:
        out.write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    n = result["counts"]
    human = (
        f"{result['label']} plan {result['plan_id']}: {len(result['items'])} items "
        f"({n['replay']} replay, {n['retry']} retry; {n['pending']} pending, {n['answered']} "
        f"answered, {n['failed']} failed), {len(result['bounded'])} bounded, "
        f"{len(result['errors'])} blocking errors, {len(result['cited_versions'])} cited papers"
        + ("; no base run: pass --from-run" if result["needs_from_run"] else "")
    )
    _emit(result, json_out, human)


# -- review records -----------------------------------------------------------------------------
@review_app.command("record")
@_guard
def review_record(
    file: Annotated[Path, typer.Option("--file", help="a JSON object with the record fields")],
    json_out: JsonOpt = False,
) -> None:
    """Store one review record (fields as the MCP tool record_research_review takes them)."""
    from . import research_reviews

    body = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(body, dict):
        raise LibraryError("invalid_argument", "the file holds one JSON object")
    try:
        out = research_reviews.record_review(_lib(), **body)
    except TypeError as e:
        raise LibraryError("invalid_argument", f"unknown or missing field: {e}") from None
    _emit(out, json_out, f"review {out['review_id']}: {out['status']} ({out['identity']})")


@review_app.command("link")
@_guard
def review_link(
    review_id: str,
    label: str,
    kind: KindOpt,
    revision: Annotated[int, typer.Option("--revision")],
    json_out: JsonOpt = False,
) -> None:
    """Link a saved dossier revision to a review (reviewed_input or author_resolved)."""
    from . import research_reviews

    out = research_reviews.link_review(_lib(), review_id, label, kind, revision)
    _emit(out, json_out, f"{out['dossier_id']}: {out['relation']}")


@review_app.command("show")
@_guard
def review_show(
    project: Annotated[str, typer.Argument(help="domain label or project")],
    review_id: Annotated[str | None, typer.Option("--review-id")] = None,
    offset: int = 0,
    json_out: JsonOpt = False,
) -> None:
    """Review records of a project, with the revisions linked to each."""
    from . import research_reviews

    out = research_reviews.get_reviews(_lib(), project, review_id=review_id, offset=offset)
    lines = [
        f"{r['review_id']} {r['created_at']}: {r['status']} ({r['identity']}), "
        f"{len(r['inputs'])} inputs, {len(r['links'])} links"
        for r in out["reviews"]
    ]
    _emit(out, json_out, "\n".join(lines) or "(no reviews)")


acquisition_app = typer.Typer(
    no_args_is_help=True,
    help="Managed research: schema and apply share the MCP contract. Other controls are owner-only.",
)
app.add_typer(acquisition_app, name="acquisition")


@acquisition_app.command("schema")
def acquisition_schema() -> None:
    """Show the protocol, command schema and host-only scope and route schemas."""
    _emit(
        dict(
            protocol=PROTOCOL,
            scope=acquisition_ledger.Scope.model_json_schema(),
            route=acquisition_provider.Route.model_json_schema(),
            command=acquisition_api.commands.json_schema(),
        ),
        True,
    )


@acquisition_app.command("status")
@_guard
def acquisition_status(json_out: JsonOpt = False) -> None:
    _emit(acquisition_policy.capabilities(_lib()), json_out)


@acquisition_app.command("install")
@_guard
def acquisition_install(library_id: str, json_out: JsonOpt = False) -> None:
    lib = _lib()
    acquisition_ledger.install(lib, library_id)
    _emit(acquisition_policy.capabilities(lib), json_out)


@acquisition_app.command("open")
@_guard
def acquisition_open(
    issuer: str, task: str, request: str, scope: Path, json_out: JsonOpt = False
) -> None:
    """Trusted host only. Never obtain task identity or workflow authority from a model."""
    spec = acquisition_ledger.Scope.model_validate_json(scope.read_bytes())
    _emit(dict(run=acquisition_ledger.open_run(_lib(), issuer, task, request, spec)), json_out)


@acquisition_app.command("apply")
@_guard
def acquisition_apply(run: str, command: Path, json_out: JsonOpt = False) -> None:
    """Apply a JSON command. Use 'auto' only for bind; never write a run handle into a file."""
    spec = acquisition_api.commands.validate_json(command.read_bytes())
    _emit(acquisition_api.apply(_lib(), run, spec), json_out)


@acquisition_app.command("route")
@_guard
def acquisition_route(run: str, route: Path, json_out: JsonOpt = False) -> None:
    """Host only: approve a public query and queue it. No external I/O."""
    spec = acquisition_provider.Route.model_validate_json(route.read_bytes())
    _emit(dict(key=acquisition_provider.enqueue(_lib(), run, spec)), json_out)


@acquisition_app.command("dispatch")
@_guard
def acquisition_dispatch(run: str, key: str, json_out: JsonOpt = False) -> None:
    """Host only: issue a previously authorized metadata page or reconcile its receipt."""
    _emit(acquisition_provider.execute(_lib(), run, key), json_out)


@acquisition_app.command("pump")
@_guard
def acquisition_pump(run: str, json_out: JsonOpt = False) -> None:
    """Host only: one pass of eligible deterministic transfers and durable handoffs."""
    _emit(acquisition_transfer.pump(_lib(), run), json_out)


@acquisition_app.command("reconcile")
@_guard
def acquisition_reconcile(run: str, json_out: JsonOpt = False) -> None:
    """Owner only: reconcile existing receipts and release staging even after rollback."""
    _emit(acquisition_transfer.reconcile(_lib(), run), json_out)


@acquisition_app.command("extend")
@_guard
def acquisition_extend(run: str, json_out: JsonOpt = False) -> None:
    """Owner only: explicitly resume after a policy budget increase."""
    acquisition_ledger.extend(_lib(), run)
    _emit(dict(extended=True), json_out)


@acquisition_app.command("control")
@_guard
def acquisition_control(
    run: str, action: Literal["pause", "resume", "cancel"], json_out: JsonOpt = False
) -> None:
    if action == "cancel":
        from .acquisition.host import cancel

        _emit(dict(action=action, unresolved_grants=cancel(_lib(), run)), json_out)
        return
    acquisition_ledger.control(_lib(), run, action)
    _emit(dict(action=action), json_out)


@app.command()
@_guard
def deploy(
    deployment_config: Annotated[
        Path | None,
        typer.Option("--deployment-config", help="Site overrides for config/default.yaml"),
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Resolve and validate without applying changes")
    ] = False,
    publish: Annotated[
        bool,
        typer.Option("--publish", help="Publish the guarded Unix release on the configured host"),
    ] = False,
    refresh_stack: Annotated[
        bool,
        typer.Option(
            "--refresh-stack", help="Reconcile an existing Compose project during maintenance"
        ),
    ] = False,
    json_out: JsonOpt = False,
) -> None:
    """Install or verify the configured library, model services, worker and MCP clients."""
    from .deployment import deploy as apply

    if _state["config"]:
        raise ValueError("Use --deployment-config and paths.config to select deployment paths")
    _emit(
        apply(deployment_config, dry_run=dry_run, publish=publish, refresh=refresh_stack), json_out
    )


openreview_app = typer.Typer(
    no_args_is_help=True,
    help="Your OpenReview sign-in, which gets past its bot check. Only the token is stored.",
)
app.add_typer(openreview_app, name="openreview")
withdrawals_app = typer.Typer(no_args_is_help=True, help="Withdrawn and retracted papers.")
app.add_typer(withdrawals_app, name="withdrawals")


def _day(seconds: float) -> str:
    return datetime.fromtimestamp(seconds).astimezone().strftime("%Y-%m-%d %H:%M %Z")


@openreview_app.command("login")
def openreview_login(json_out: JsonOpt = False) -> None:
    """Sign in and keep the token (a week at most). Run it yourself in your own terminal."""
    try:
        username = typer.prompt("OpenReview e-mail or profile ID", err=True)
        password = typer.prompt("Password", hide_input=True, err=True)
        expires = openreview_api.login(
            username, password, lambda what: typer.prompt(what, err=True)
        )
    except LibraryError as e:
        _fail(e, json_out)
    path = str(openreview_api.token_file())
    _emit(
        dict(token_file=path, expires=_day(expires)),
        json_out,
        f"Signed in until {_day(expires)}. Token stored in {path}",
    )


@openreview_app.command("check")
def openreview_check(forum: str, json_out: JsonOpt = False) -> None:
    """Read one paper (its forum ID) to see that the sign-in works. Stores nothing."""
    try:
        result = openreview_api.probe(forum)
    except (LibraryError, httpx.HTTPError) as e:
        _fail(e, json_out)
    _emit(result, json_out)


@withdrawals_app.command("list")
@_guard
def withdrawals_list(json_out: JsonOpt = False) -> None:
    """Show which papers sources have withdrawn, and the notices an operator has cleared."""
    _emit(_lib().registry.withdrawals(), json_out)


@withdrawals_app.command("clear")
@_guard
def withdrawals_clear(
    identifier: Annotated[str, typer.Argument(help="As `withdrawals list` shows it")],
    reason: Annotated[str, typer.Option(help="Why the notice is wrong; kept with it")],
    json_out: JsonOpt = False,
) -> None:
    """Take back a wrong notice (library owner only). The paper returns to search and to the tasks
    that lost it, and the same claim of its source does not hide it again."""
    _emit(acquisition_withdrawals.clear(_lib(), identifier, reason), json_out)


@withdrawals_app.command("check")
@_guard
def withdrawals_check(
    limit: Annotated[
        int, typer.Option(help="Stop after this many papers; the next run continues")
    ] = 0,
    json_out: JsonOpt = False,
) -> None:
    """Ask arXiv which held or listed papers are withdrawn and update the list; one request per
    3 seconds."""

    def report(counts: dict[str, int]) -> None:
        if not counts["checked"] % 100:
            typer.echo(json.dumps(counts), err=True)

    _emit(acquisition_withdrawals.check(_lib(), limit, report=report), json_out)


def main() -> None:
    try:
        app()
    except BrokenPipeError:
        sys.exit(0)


if __name__ == "__main__":
    main()
