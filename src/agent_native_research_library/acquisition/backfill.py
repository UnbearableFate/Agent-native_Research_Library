"""Owner repair of missing bibliography. No PDF fetch, title search or registration.

Run as a module against an offline, backed-up installation. Dry-run and local-only by
default. Each JSON line is a checkpoint; resume with --after the last paper_id from
the same pass. A provider opt-in also paces dry-run requests in the host ledger.
"""

import argparse
import json
import os
import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

from .. import search_index
from ..autonomy import digest, require
from ..dates import PUBLIC_KINDS, normalise_date, reported_year
from ..errors import LibraryError
from ..identifiers import identity_key, parse_identifier
from ..library import Library
from ..registry import WITHDRAWN_PAPERS, Registry, dates_of_record
from ..schemas import PaperDate, PaperIdentifier, PaperRecord, utcnow
from . import openreview, policy, provider, sources
from .facts import SourceFacts

FIELDS = ("title", "authors", "abstract", "year")
BATCH = 25


def _summary(value: Any) -> Any:
    if isinstance(value, (list, str)):
        return {"length": len(value), "digest": digest(value)}
    return value


class Repair:
    """Proposed additions for exactly one existing paper, identical in dry and apply modes.
    ``ended``: the clearances that sources have made void in this pass, for whichever paper."""

    def __init__(
        self, lib: Library, paper: dict[str, Any], *, apply: bool, ended: dict[str, int]
    ) -> None:
        self.apply, self.ended = apply, ended
        self.paper = paper
        self.pid = paper["paper_id"]
        self.values: dict[str, Any] = {}
        self.origins: dict[str, str] = {}
        self.conflicts: list[dict[str, Any]] = []
        self.errors: dict[str, str] = {}
        self.dates: list[tuple[str, PaperDate]] = []
        self.missing = {name for name in FIELDS if not paper[name]}
        if not paper["first_public_date"]:
            self.missing.add("public_date")
        elif "year" in self.missing:
            self.offer("catalog", "year", reported_year(paper["first_public_date"]))
        for version in paper["versions"]:
            label = version["version_label"]
            if (
                version["source"] == "arxiv"
                and re.fullmatch(r"v[1-9]\d*", label)
                and not version["version_date"]
            ):
                self.missing.add("arxiv_version:" + label)
        for version in paper["versions"]:
            if not self.missing:
                break
            if not version["digest"] or version["integrity"] != "ok":
                continue
            sidecar = lib.cfg.metadata_dir / self.pid / (version["version_id"] + ".json")
            try:
                if sidecar.is_symlink() or not sidecar.resolve().is_relative_to(
                    lib.cfg.metadata_dir.resolve()
                ):
                    continue
                data = json.loads(sidecar.read_bytes())
                if not isinstance(data, dict) or data.get("digest") != version["digest"]:
                    continue
                record = PaperRecord.model_validate(data["record"])
            except (OSError, ValueError, KeyError):
                continue
            if (
                not record.identifiers
                or any(
                    i.value not in paper["identifiers"].get(i.namespace, [])
                    for i in record.identifiers
                )
                or record.version != version["version_label"]
            ):
                continue
            self.add("holding", record)

    def offer(self, origin: str, name: str, value: Any) -> None:
        if not value:
            return
        known = self.paper.get(name) or self.values.get(name)
        if known and known != value:
            self.conflicts.append(
                dict(source=origin, field=name, kept=_summary(known), observed=_summary(value))
            )
        elif name in self.missing:
            self.values[name] = value
            self.origins[name] = origin
            self.missing.remove(name)

    def add(self, origin: str, record: PaperRecord) -> None:
        title = self.paper["title"] or self.values.get("title")
        if title and record.title and sources._plain(title) != sources._plain(record.title):
            self.offer(origin, "title", record.title)
            return  # title differences across editions need inspection before filling other gaps
        for name in FIELDS:
            self.offer(origin, name, getattr(record, name))
        for claim in dates_of_record(record):
            date = normalise_date(claim.value)
            if not date:
                continue
            if claim.kind in PUBLIC_KINDS:
                self.offer(origin, "year", reported_year(date[0]))
                if int(date[0][:4]) != (self.paper["year"] or self.values.get("year")):
                    continue
                key = "public_date"
            elif claim.kind == "arxiv_version" and claim.detail:
                key = "arxiv_version:" + claim.detail
            else:
                continue
            if key in self.missing:
                self.offer(origin, key, date[0])
                self.dates.append((record.source, claim))

    def heed(
        self,
        lib: Library,
        asked: tuple[str, str],
        names: list[tuple[str, str]],
        claim: str | None,
        before: Mapping[str, int],
    ) -> None:
        """``sources.heed`` for a repair: a source that withdraws the paper ends it, but the paper
        is not listed here. That it says nothing counts for the rest of the pass, also a dry one."""
        if claim is not None:
            require(lib.registry.cleared(asked, names, claim, self.ended), "withdrawn")
            return
        if self.apply:
            lib.registry.mark_sound(*asked, names, before)
        for name in before.keys() & {f"{space}:{value}" for space, value in (asked, *names)}:
            self.ended[name] = before[name]

    def observe(self, source: str, facts: SourceFacts, versions: list[PaperDate]) -> None:
        dates = list(versions)
        if facts.published:
            dates.append(PaperDate(kind=facts.date_kind, value=facts.published))
        self.add(
            source,
            PaperRecord(
                identifiers=[],
                source=facts.source,
                title=facts.title,
                authors=facts.authors,
                abstract=facts.abstract,
                dates=dates,
            ),
        )

    def commit(self, lib: Library) -> None:
        # Never call upsert: no identifier, alias, version, receipt or job can be created here.
        now = utcnow()
        record = PaperRecord(
            identifiers=[], source="repair", **{k: v for k, v in self.values.items() if k in FIELDS}
        )
        with lib.registry.write(durable=True) as c:
            row = c.execute(
                f"SELECT * FROM papers WHERE paper_id=? AND paper_id NOT IN ({WITHDRAWN_PAPERS})",  # noqa: S608
                (self.pid,),
            ).fetchone()
            require(row, "withdrawn")
            require(
                all(
                    row[k] == self.paper[k]
                    for k in ("title", "year", "abstract", "first_public_date")
                )
                and json.loads(row["authors_json"]) == self.paper["authors"],
                "stale_record",
            )
            differences = Registry._fill_paper(c, self.pid, record, now)
            for source, claim in self.dates:
                Registry._store_dates(
                    c, self.pid, source, [claim], now, fill_only_conflicts=differences
                )
            require(not differences, "stale_record")


@contextmanager
def _answer(
    lib: Library,
    transport: httpx.BaseTransport | None,
    identifiers: list[PaperIdentifier],
    url: str,
    pace: str,
    hosts: provider.Hosts,
    *,
    headers: dict[str, str] | None = None,
    about: str | None = None,
) -> Iterator[Any]:
    """The answer about these papers. The source is sent nothing else until the block ends."""

    def check(_: Any) -> None:
        allowed = policy.read(lib)[0].providers
        for ident in identifiers:
            require(sources.source_of(ident) in allowed, "source_not_configured")
            require(
                not lib.registry.withdrawn_identifier(ident.namespace, ident.value), "withdrawn"
            )

    with provider.paced(
        lib,
        pace,
        url,
        transport,
        hosts=hosts,
        headers=headers,
        follow=False,
        wait=True,
        before=check,
        about=about,
    ) as response:
        if pace == "openreview":
            yield openreview.note_of(response)
            return
        provider.check(response)
        body = bytearray()
        for chunk in response.iter_bytes(65536):
            body.extend(chunk)
            require(len(body) <= 16 * 1024**2, "too_large")
        yield bytes(body)


def _lookup(
    lib: Library, transport: httpx.BaseTransport | None, ident: PaperIdentifier, row: Repair
) -> None:
    if ident.namespace == "arxiv":
        url, name = sources.history_url(ident.value), identity_key(ident)
        before = lib.registry.clearances()
        with _answer(
            lib, transport, [ident], url, "arxiv", provider.ARXIV_HOSTS, about=name
        ) as data:
            history = sources.parse_history(data, ident.value)
            row.heed(lib, ("arxiv", ident.value), [], history.withdrawal(), before)
        row.observe(
            "arxiv",
            history.facts,
            [
                PaperDate(kind="arxiv_version", detail=label, value=day)
                for label, day, size in history.versions
                if size
            ],
        )
        return
    session = openreview.session()
    if not session:
        raise LibraryError("login_required", "No OpenReview session")
    for api in (openreview.API, openreview.API_V1):
        url, auth = f"{api}/notes?id={ident.value}", openreview.headers(session[0])
        with _answer(
            lib, transport, [ident], url, "openreview", openreview.HOSTS, headers=auth
        ) as note:
            pass
        if note:
            facts = sources.openreview_facts(note, ident)
            require(not openreview.withdrawn(note), "withdrawn")
            row.observe("openreview", facts, [])
            return
    raise LibraryError("not_found", "Missing note")


def _openalex(
    lib: Library, transport: httpx.BaseTransport | None, batch: dict[PaperIdentifier, Repair]
) -> None:
    field = "doi" if next(iter(batch)).namespace == "doi" else "id"
    params = {
        "filter": field + ":" + "|".join(i.value for i in batch),
        "per_page": len(batch),
        "select": "id,doi,is_retracted,title,authorships,abstract_inverted_index,publication_date,publication_year",
    }
    url = str(httpx.URL("https://api.openalex.org/works", params=params))
    matches: dict[PaperIdentifier, dict[str, Any]] = {}
    before = lib.registry.clearances()
    with _answer(
        lib, transport, list(batch), url, "openalex", {"api.openalex.org": "/works"}
    ) as raw:
        try:
            for record in json.loads(raw)["results"]:
                ident = parse_identifier(record[field])
                require(ident in batch and ident not in matches, "metadata_conflict")
                matches[ident] = record
        except (TypeError, KeyError, ValueError) as exc:
            raise LibraryError("invalid_page", "Invalid OpenAlex batch") from exc
        for ident, row in batch.items():
            found = matches.get(ident)
            if not found:
                row.errors["openalex"] = "not_found"
            elif not isinstance(found.get("is_retracted"), bool):
                row.errors["openalex"] = "invalid_page"
            else:
                asked = (ident.namespace.value, ident.value)
                claim = sources.RETRACTED if found["is_retracted"] else None
                try:
                    row.heed(lib, asked, sources.openalex_names(found), claim, before)
                except LibraryError as exc:
                    row.errors["openalex"] = exc.code
                else:
                    row.observe("openalex", sources.openalex_facts(found, ident), [])


def _providers(
    lib: Library, rows: list[Repair], enabled: set[str], transport: httpx.BaseTransport | None
) -> None:
    for namespace in ("arxiv", "doi", "openalex", "openreview"):
        if ("doi" if namespace == "openalex" else namespace) not in enabled:
            continue
        batch = {}
        for row in rows:
            if not row.missing or "withdrawn" in row.errors.values():
                continue
            aliases = row.paper["identifiers"].get(namespace, [])
            if not aliases:
                continue
            if len(aliases) != 1:
                row.errors[namespace] = "ambiguous_alias"
                continue
            try:
                ident = parse_identifier(namespace + ":" + aliases[0])
                require(ident.namespace == namespace and not ident.version, "invalid_identifier")
                if namespace in ("doi", "openalex"):
                    # Do not interpret a DOI's punctuation as OpenAlex filter operators.
                    require(not re.search(r"[,|!+%]", ident.value), "unsupported_filter")
                    batch[ident] = row
                else:
                    _lookup(lib, transport, ident, row)
            except ValueError:
                row.errors[namespace] = "invalid_identifier"
            except provider.Refused:
                raise  # it would refuse every other row as well
            except LibraryError as exc:
                row.errors[namespace] = exc.code
        if batch:
            try:
                _openalex(lib, transport, batch)
            except provider.Refused:
                raise
            except LibraryError as exc:
                for row in batch.values():
                    row.errors[namespace] = exc.code


def backfill(
    lib: Library,
    expected: str,
    *,
    apply: bool = False,
    providers: tuple[str, ...] = (),
    after: str = "",
    limit: int = 0,
    transport: httpx.BaseTransport | None = None,
    report: Callable[[dict[str, Any]], None] = lambda row: None,
) -> dict[str, Any]:
    require(lib.registry.library_id() == expected, "wrong_library")
    require(
        os.getuid() == os.geteuid() == lib.actor_uid == lib.cfg.home.stat().st_uid, "wrong_owner"
    )
    require(limit >= 0, "invalid_page")
    enabled = set(providers)
    if enabled:
        require(enabled <= set(policy.read(lib)[0].providers), "source_not_configured")
    counts: Counter[str] = Counter(checked=0, changed=0, excluded=0, conflicts=0, errors=0)
    fields: Counter[str] = Counter()
    origins: Counter[str] = Counter()
    gaps: Counter[str] = Counter()
    ended: dict[str, int] = {}
    while not limit or counts["checked"] < limit:
        with lib.registry.read() as c:
            ids = c.execute(
                f"SELECT paper_id FROM papers WHERE source_kind='paper' AND paper_id>? "  # noqa: S608
                f"AND paper_id NOT IN ({WITHDRAWN_PAPERS}) AND ("
                "NOT coalesce(length(title),0) OR NOT coalesce(length(abstract),0) OR "
                "authors_json='[]' OR year IS NULL OR first_public_date IS NULL OR EXISTS ("
                "SELECT 1 FROM versions v WHERE v.paper_id=papers.paper_id AND v.source='arxiv' "
                "AND v.version_label GLOB 'v[1-9]*' AND json_extract(v.metadata_json, '$.updated_at') IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM paper_dates d WHERE d.paper_id=papers.paper_id "
                "AND d.kind='arxiv_version' AND d.detail=v.version_label))) ORDER BY paper_id LIMIT ?",
                (after, min(BATCH, limit - counts["checked"]) if limit else BATCH),
            ).fetchall()
        if not ids:
            break
        rows = []
        for (pid,) in ids:
            paper = lib.registry.get_paper(pid)
            if paper and not paper["withdrawn"]:
                rows.append(Repair(lib, paper, apply=apply, ended=ended))
        _providers(lib, rows, enabled, transport)
        for row in rows:
            counts["checked"] += 1
            diff = {}
            if "withdrawn" in row.errors.values():
                counts["excluded"] += 1
            elif row.values:
                if apply:
                    row.commit(lib)
                counts["changed"] += 1
                fields.update(row.values.keys())
                origins.update(row.origins.values())
                diff = {
                    k: dict(
                        source=row.origins[k], before=_summary(row.paper.get(k)), after=_summary(v)
                    )
                    for k, v in row.values.items()
                }
            counts["conflicts"] += len(row.conflicts)
            counts["errors"] += len(row.errors)
            gaps.update(row.missing)
            report(
                dict(
                    paper_id=row.pid,
                    applied=bool(apply and diff),
                    changes=diff,
                    conflicts=row.conflicts,
                    errors=row.errors,
                    missing=sorted(row.missing),
                )
            )
        after = ids[-1][0]
    # Idempotent even when recovering after the final registry commit but before this sync.
    index = search_index.sync_papers(lib) if apply else None
    return dict(
        dry_run=not apply,
        counts=dict(counts),
        by_field=dict(fields),
        by_source=dict(origins),
        missing=dict(gaps),
        last_paper_id=after or None,
        lexical=index,
    )


def main() -> None:
    from .supervisor import checked_library

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--library-id", required=True)
    parser.add_argument("--after", default="")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument(
        "--source", action="append", choices=("arxiv", "doi", "openreview"), default=[]
    )
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    summary = backfill(
        checked_library(args.config),
        args.library_id,
        apply=args.apply,
        providers=tuple(args.source),
        after=args.after,
        limit=args.limit,
        report=lambda row: print(json.dumps(row), flush=True),
    )
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
