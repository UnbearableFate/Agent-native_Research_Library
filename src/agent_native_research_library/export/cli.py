"""Standalone Typer app: ``passport`` and ``bibtex`` export commands.

Mount it from the main CLI with ``app.add_typer(export_cli.app, name="export")`` or run it
directly. Failures exit 1 with a stable error code; nothing is written on a failed validation
except a ``*-INVALID`` directory kept for inspection.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated, Any

import typer

from agent_native_research_library.config import load_config
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowError
from agent_native_research_library.security import redact

from .bibtex import render_bibtex
from .fileio import write_new_file_atomic
from .model import ExportError, SelectionParams, assign_citation_keys, select_candidates
from .passport import ExportValidationError, export_passport
from .pdfs import export_pdfs

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Export library papers as an ARS Material Passport snapshot, BibTeX, or a read-only PDF folder.",
)

ConfigOpt = Annotated[Path | None, typer.Option("--config", help="config.yaml")]
QuestionOpt = Annotated[
    str | None, typer.Option("--question", "-q", help="research question (top-N papers)")
]
PaperOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--paper", "-p", help="paper id/alias (arxiv:..., doi:..., 32-hex id); repeatable; complete"
    ),
]
PaperFileOpt = Annotated[
    Path | None, typer.Option("--paper-file", help="file with one paper id per line (# comments)")
]
ProjectOpt = Annotated[
    str | None,
    typer.Option("--project", help="project filter (question) or enumerate its papers (alone)"),
]
JsonOpt = Annotated[bool, typer.Option("--json", help="machine-readable summary")]


def _params(
    question: str | None,
    paper: list[str] | None,
    paper_file: Path | None,
    project: str | None,
    year_from: int | None,
    year_to: int | None,
    observed_since: str | None,
    observed_until: str | None,
    cap: int,
    dataset: str | None,
) -> SelectionParams:
    ids = list(paper or [])
    if paper_file is not None:
        for line in paper_file.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                ids.append(line)
    return SelectionParams(
        question=question,
        paper_ids=ids,
        project=project,
        year_from=year_from,
        year_to=year_to,
        observed_since=observed_since,
        observed_until=observed_until,
        cap=cap,
        dataset=dataset,
    )


def _fail(e: Exception) -> None:
    if isinstance(e, ExportError | LibraryError):
        code, msg = e.code, e.message
    elif isinstance(e, RagflowError):
        code, msg = "ragflow_error", str(e)
    else:
        code, msg = "error", f"{type(e).__name__}: {e}"
    typer.echo(f"error [{code}]: {redact(msg)}", err=True)
    raise typer.Exit(1)


def _ars_roots(given: list[Path] | None) -> list[Path]:
    if given:
        return list(given)
    env = os.environ.get("ARS_ROOT", "")
    return [Path(p) for p in env.split(os.pathsep) if p]


@app.command()
def passport(
    out: Annotated[
        Path | None,
        typer.Option("--out", help="export root; a timestamped subdirectory is created in it"),
    ] = None,
    question: QuestionOpt = None,
    paper: PaperOpt = None,
    paper_file: PaperFileOpt = None,
    project: ProjectOpt = None,
    year_from: Annotated[
        int | None, typer.Option(help="publication year >= (search/project)")
    ] = None,
    year_to: Annotated[
        int | None, typer.Option(help="publication year <= (search/project)")
    ] = None,
    observed_since: Annotated[
        str | None, typer.Option(help="YYYY-MM-DD: keep papers observed on/after (search/project)")
    ] = None,
    observed_until: Annotated[
        str | None, typer.Option(help="YYYY-MM-DD: keep papers observed on/before")
    ] = None,
    cap: Annotated[int, typer.Option(help="candidate cap for --question (max 50)")] = 20,
    dataset: Annotated[str | None, typer.Option(help="dataset name (default: primary)")] = None,
    ars_root: Annotated[
        list[Path] | None,
        typer.Option(
            "--ars-root",
            help="upstream ARS `ars` dir holding scripts/check_literature_corpus_schema.py "
            "(repeatable; or $ARS_ROOT, os.pathsep separated)",
        ),
    ] = None,
    validator_python: Annotated[
        str | None,
        typer.Option(
            help="python for the upstream validator (needs pyyaml, jsonschema[format], ruamel.yaml)"
        ),
    ] = None,
    no_validate: Annotated[
        bool,
        typer.Option("--no-validate", help="skip the upstream validator (recorded in manifest)"),
    ] = False,
    no_abstract: Annotated[
        bool, typer.Option("--no-abstract", help="omit the (private) abstract field")
    ] = False,
    bibtex: Annotated[bool, typer.Option("--bibtex", help="also write references.bib")] = False,
    timeout: Annotated[float, typer.Option(help="validator timeout, seconds")] = 120.0,
    config: ConfigOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Export a passport.yaml + rejection_log.yaml + export_manifest.json snapshot."""
    try:
        cfg = load_config(config)
        lib = Library(cfg)
        params = _params(
            question, paper, paper_file, project, year_from, year_to, observed_since,
            observed_until, cap, dataset,
        )  # fmt: skip
        res = export_passport(
            lib,
            params,
            out if out is not None else cfg.exports_dir,
            ars_roots=_ars_roots(ars_root),
            validator_python=validator_python,
            validate=not no_validate,
            include_abstract=not no_abstract,
            bibtex=bibtex,
            timeout_s=timeout,
        )
    except ExportValidationError as e:
        typer.echo(f"error [{e.code}]: {redact(e.message)}", err=True)
        raise typer.Exit(1) from e
    except Exception as e:  # noqa: BLE001
        _fail(e)
        return
    m = res.manifest
    summary: dict[str, Any] = {
        "directory": str(res.directory),
        "included": len(m["included_paper_ids"]),
        "omitted": len(m["omitted"]),
        "validation": m["validation"]["status"],
        "warnings": m["warnings"],
        "files": {k: str(v) for k, v in res.files.items()},
    }
    if json_out:
        typer.echo(json.dumps(summary, ensure_ascii=False))
    else:
        typer.echo(
            f"exported {summary['included']} papers ({summary['omitted']} omitted, see "
            f"rejection_log.yaml) -> {res.directory}\nupstream validation: {summary['validation']}"
        )
        for w in summary["warnings"]:
            typer.echo(f"warning: {w}", err=True)


@app.command()
def bibtex(
    out: Annotated[
        Path | None, typer.Option("--out", help="new .bib file (never overwritten); default stdout")
    ] = None,
    question: QuestionOpt = None,
    paper: PaperOpt = None,
    paper_file: PaperFileOpt = None,
    project: ProjectOpt = None,
    year_from: Annotated[int | None, typer.Option(help="publication year >=")] = None,
    year_to: Annotated[int | None, typer.Option(help="publication year <=")] = None,
    observed_since: Annotated[str | None, typer.Option(help="YYYY-MM-DD")] = None,
    observed_until: Annotated[str | None, typer.Option(help="YYYY-MM-DD")] = None,
    cap: Annotated[int, typer.Option(help="candidate cap for --question (max 50)")] = 20,
    dataset: Annotated[str | None, typer.Option(help="dataset name (default: primary)")] = None,
    config: ConfigOpt = None,
) -> None:
    """Write BibTeX from registry metadata; keys equal the passport citation_key values."""
    try:
        lib = Library(load_config(config))
        params = _params(
            question, paper, paper_file, project, year_from, year_to, observed_since,
            observed_until, cap, dataset,
        )  # fmt: skip
        sel = select_candidates(lib, params)
        text, skipped = render_bibtex(lib, sel, assign_citation_keys(lib))
        if out is None:
            typer.echo(text, nl=False)
        else:
            write_new_file_atomic(out.expanduser(), text)
    except FileExistsError as e:
        typer.echo(f"error [file_exists]: {e} already exists; refusing to overwrite", err=True)
        raise typer.Exit(1) from e
    except Exception as e:  # noqa: BLE001
        _fail(e)
        return
    for s in skipped:
        typer.echo(
            f"skipped {s['paper_id']}: {s['reason']} (missing: {', '.join(s['missing_fields'])})",
            err=True,
        )
    for o in sel.omissions:
        typer.echo(f"omitted {o.paper_id or o.requested_id}: {o.reason} {o.detail or ''}", err=True)
    if out is not None:
        typer.echo(f"wrote {out}", err=True)


@app.command()
def pdfs(
    dest: Annotated[Path, typer.Argument(help="new or previously exported directory")],
    question: QuestionOpt = None,
    paper: PaperOpt = None,
    paper_file: PaperFileOpt = None,
    project: ProjectOpt = None,
    year_from: Annotated[int | None, typer.Option(help="publication year >=")] = None,
    year_to: Annotated[int | None, typer.Option(help="publication year <=")] = None,
    observed_since: Annotated[str | None, typer.Option(help="YYYY-MM-DD")] = None,
    observed_until: Annotated[str | None, typer.Option(help="YYYY-MM-DD")] = None,
    cap: Annotated[int, typer.Option(help="candidate cap for --question (max 50)")] = 20,
    dataset: Annotated[str | None, typer.Option(help="dataset name (default: primary)")] = None,
    prune: Annotated[
        bool, typer.Option(help="remove files this export made earlier that are no longer selected")
    ] = False,
    json_out: JsonOpt = False,
    config: ConfigOpt = None,
) -> None:
    """Copy archived PDFs into a read-only directory (names + INDEX) to read on another machine.

    Pull it one-way, e.g. ``rsync -a --delete host:dir/ ~/Papers/``. Never writes into the library.
    """
    try:
        lib = Library(load_config(config))
        params = _params(
            question, paper, paper_file, project, year_from, year_to, observed_since,
            observed_until, cap, dataset,
        )  # fmt: skip
        report = export_pdfs(lib, select_candidates(lib, params), dest, prune=prune)
    except Exception as e:  # noqa: BLE001
        _fail(e)
        return
    if json_out:
        typer.echo(json.dumps(report, indent=1, default=str))
    else:
        typer.echo(
            f"{report['papers']} papers in {report['destination']}: {report['copied']} copied, "
            f"{report['unchanged']} unchanged, {len(report['pruned'])} pruned, "
            f"{len(report['skipped'])} skipped"
        )
        for sk in report["skipped"]:
            typer.echo(f"skipped {sk['paper_id']}: {sk['reason']}", err=True)
        for om in report["omitted_by_selection"]:
            who = om.get("paper_id") or om.get("requested_id")
            typer.echo(f"omitted {who}: {om['reason']} {om.get('detail') or ''}", err=True)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
