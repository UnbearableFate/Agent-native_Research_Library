"""Offline migration only: run as python -m scripts.novelty_migrate."""

from pathlib import Path
from typing import Annotated

import typer

from agent_native_research_library import cli, novelty
from agent_native_research_library.cli import JsonOpt, _emit, _guard, _novelty_project
from scripts import novelty_import as legacy

novelty_app = typer.Typer()


@novelty_app.command("import")
@_guard
def novelty_import(
    path: Annotated[Path, typer.Argument(help="a legacy .novelty directory")],
    project: Annotated[str | None, typer.Option(help="default: its repository's name")] = None,
    apply: Annotated[
        bool, typer.Option(help="write to the registry (default: describe only)")
    ] = False,
    json_out: JsonOpt = False,
) -> None:
    """Import the file records of the old novelty-check skill. Read-only on the source."""

    src = path.expanduser().resolve()
    name = project or novelty.default_project(src.parent)
    out = legacy.import_legacy(cli._lib(), src, project=name, apply=apply)
    human = (
        f"{'imported' if apply else 'would import'} into project {out['project']}: "
        f"{out['papers_usable']}/{out['paper_files']} paper records, {out['evidence_rows']} evidence "
        f"rows, {out['query_rows']} queries; skipped {len(out['skipped'])}; "
        f"{len(out['papers_without_evidence'])} papers without evidence rows; "
        f"{len(out['warnings'])} warnings" + ("" if apply else "  (dry run; add --apply to write)")
    )
    _emit(out, json_out, human)


@novelty_app.command("adopt")
@_guard
def novelty_adopt(
    label: Annotated[str, typer.Argument(help="exact claim label of the imported rows")],
    claim: Annotated[str, typer.Argument(help="claim id to attach them to, e.g. C1")],
    project: Annotated[str | None, typer.Option()] = None,
    json_out: JsonOpt = False,
) -> None:
    """Attach imported evidence rows (by their old claim label) to a claim of the project."""

    _emit(
        legacy.adopt_imported_evidence(cli._lib(), _novelty_project(project), label, claim),
        json_out,
    )


if __name__ == "__main__":
    novelty_app()
