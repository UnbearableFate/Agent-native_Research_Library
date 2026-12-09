"""``research-library`` command line. Every command prints JSON with ``--json``; failures exit 1."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Annotated, Any

import typer

from . import service
from .config import Config, load_config
from .library import Library, LibraryError
from .ragflow import RagflowError
from .retrieval import read_paper, search_local
from .security import redact
from .worker import Worker

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Agent-native research library: shared paper archive + search.",
)
_state: dict[str, Any] = {"json": False, "config": None}
JsonOpt = Annotated[bool, typer.Option("--json", help="Machine-readable JSON output.")]


@app.callback()
def _main(
    config: Annotated[Path | None, typer.Option("--config", help="config.yaml")] = None,
    verbose: Annotated[bool, typer.Option("--verbose")] = False,
) -> None:
    _state["config"] = config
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
    local: Annotated[bool, typer.Option("--local")] = False,
    online: Annotated[bool, typer.Option("--online")] = False,
    sources: Annotated[str | None, typer.Option(help="comma separated, e.g. arxiv")] = None,
    top_k: int = 10,
    level: str = "passage",
    limit: int = 20,
    year_from: int | None = None,
    year_to: int | None = None,
    project: Annotated[str | None, typer.Option(help="restrict local search")] = None,
    cursor: str | None = None,
    json_out: JsonOpt = False,
) -> None:
    """Search the local library (default) and/or online literature sources."""
    lib = _lib()
    out: dict[str, Any] = {}
    if local or not online:
        out["local"] = search_local(
            lib, query, top_k=top_k, level=level, filters={"project": project} if project else None
        )
    if online:
        out["online"] = asyncio.run(
            service.search_online(
                lib,
                query,
                sources=sources.split(",") if sources else None,
                limit=limit,
                filters={"year_from": year_from, "year_to": year_to},
                cursor=cursor,
            )
        )
    lines: list[str] = []
    for r in (out.get("local") or {}).get("results", []):
        loc = f"p.{r['page']}" if r.get("page") else "p.?"
        if "matches" in r:
            lines.append(f"{r['score']:.4f} {r.get('title') or r['paper_id']}")
            continue
        lines.append(
            f"{r['score']:.4f} [{r.get('title') or r['paper_id'][:8]}] {loc}: {r['text'][:110]!r}"
        )
    for r in (out.get("online") or {}).get("results", []):
        mark = "*" if r.get("in_library") else " "
        lines.append(
            f"{mark} {r['score']:.4f} {','.join(f'{i["namespace"]}:{i["value"]}' for i in r['identifiers'][:1])}"
            f" {r.get('title')} ({r.get('year')})"
        )
    for s in (out.get("online") or {}).get("sources", []):
        if s["status"] != "ok":
            lines.append(f"! source {s['source']}: {s['status']} {s.get('error')}")
    _emit(out, json_out, "\n".join(lines) or "(no results)")


@app.command()
@_guard
def fetch(
    identifier: str,
    project: str | None = None,
    task_id: str | None = None,
    agent: str | None = None,
    wait: bool = False,
    timeout: float = 300.0,
    refresh: bool = False,
    json_out: JsonOpt = False,
) -> None:
    """Archive + index a paper by arXiv ID/DOI/URL. Idempotent; returns a durable receipt."""
    r = service.fetch_paper(
        _lib(),
        identifier,
        project=project,
        task_id=task_id,
        agent=agent,
        wait=wait,
        wait_timeout_s=timeout,
        refresh=refresh,
    )
    _emit(r, json_out)


@app.command("import")
@_guard
def import_cmd(
    path: str, project: str | None = None, title: str | None = None, json_out: JsonOpt = False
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
def retry(job_id: str, json_out: JsonOpt = False) -> None:
    """Requeue a permanently failed job (after fixing the cause)."""
    _emit(service.retry_job(_lib(), job_id), json_out)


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
    agent: str | None = None,
    project: str | None = None,
    json_out: JsonOpt = False,
) -> None:
    """Bounded text of a paper (records an honest read observation)."""
    r = read_paper(
        _lib(),
        paper_id,
        version_id=version,
        page=page,
        max_chars=max_chars,
        offset=offset,
        section=section,
        agent=agent,
        project=project,
    )
    _emit(r, json_out, (r.get("text") or r.get("note") or "") + f"\n[scope={r['read_scope']}]")


@app.command("record-access")
@_guard
def record_access(
    event_id: str,
    identifier: str,
    action: str,
    scope: str = "unknown",
    locator: str | None = None,
    project: str | None = None,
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


@app.command()
@_guard
def worker(
    once: Annotated[bool, typer.Option(help="process due jobs then exit")] = False,
    json_out: JsonOpt = False,
) -> None:
    """Run the durable job worker (single process)."""
    w = Worker(_lib())
    if once:
        n = 0
        while w.run_once():
            n += 1
        _emit({"processed": n}, json_out)
        return
    w.run_forever()


def main() -> None:
    try:
        app()
    except BrokenPipeError:
        sys.exit(0)


if __name__ == "__main__":
    main()
