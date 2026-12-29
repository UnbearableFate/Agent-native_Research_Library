"""Optional, local working lineage. Confirmation is neither granted nor required here."""

import json
import re
from sqlite3 import Connection
from typing import Literal

from pydantic import Field

from . import audit, native_text, refresh
from . import dossiers as ds
from .autonomy import Strict, digest, require
from .draft_ops import Row, Target, check_target, lookup, record
from .errors import LibraryError
from .library import Library
from .quotes import CHECKPOINT_DEADLINE_S, IndexCache
from .storage import hash_file

RULE = 2


class Scope(Strict):
    baseline: str = Field(min_length=1)
    setting: str = Field(min_length=1)
    questions: list[str] = Field(min_length=1)
    inclusions: list[str]
    exclusions: list[str]


class Selection(Target):
    label: str
    scope: Scope
    cutoff_date: str
    pin: str | None = None
    scan_limit: int = Field(default=128, ge=1, le=1048576)


class Route(Strict):
    source: str = Field(min_length=1)
    query: str = Field(min_length=1)
    task_id: str
    window_from: int | None = None
    window_to: int | None = None


class Brief(Selection):
    mode: Literal["build", "patch", "refresh"]
    run: str
    parent: str | None
    routes: list[Route] = Field(max_length=256)


class Validation(Brief):
    operation_id: str = Field(min_length=1, max_length=128)
    survey_id: str
    inventory_id: str
    cards: dict[str, list[str]]
    changed_cards: list[str] = []
    material_gaps: list[str]
    commit: bool = False


def pair(c: Connection, t: Selection, iid: str, heads: bool = False) -> tuple[Row, list[Row]]:
    row = c.execute(
        "SELECT * FROM dossiers WHERE dossier_id=? AND label=? AND kind='problem_inventory'",
        (iid, t.label),
    ).fetchone()
    require(row, "missing_inventory")
    state, base = ds.pair_state(c, dict(row))
    require(base and state not in ("invalid_pin", "legacy_unpaired"), "invalid_pin")
    assert base is not None
    s = ds._row(c, t.label, "survey", base["revision"])
    if not s:
        raise LibraryError("invalid_pin", "missing survey")
    rows = [s, dict(row)]
    for r in rows:
        require(
            r["project"] == t.project and r["digest"] == ds._digest(r["text"]),
            "invalid_project_or_digest",
        )
        if heads:
            require(ds._head(c, t.label, r["kind"]) == r["revision"], "stale_head")
    return dict(
        survey=ds._pin_view(s),
        inventory=ds._pin_view(row),
        cutoff_date=row["cutoff_date"],
        confirmed=state == "confirmed_pair",
    ), rows


def reviews(c: Connection, t: Selection, p: Row) -> Row:
    ids = []
    blocked = False
    for r in c.execute(
        "SELECT * FROM research_reviews WHERE project=? AND (cutoff_date=? OR cutoff_date IS NULL)",
        (t.project, p["cutoff_date"]),
    ):
        inputs = json.loads(r["inputs_json"])

        def hit(k: str, role: str, inputs: list[Row] = inputs) -> bool:
            return any(
                x["digest"] == p[k]["digest"]
                and x.get("kind", x["name"]) == role
                and x.get("label", t.label) == t.label
                and x.get("revision", p[k]["revision"]) == p[k]["revision"]
                for x in inputs
            )

        if {p[k]["digest"] for k in ("survey", "inventory")} <= {x["digest"] for x in inputs}:
            if (
                r["cutoff_date"] == p["cutoff_date"]
                and hit("survey", "survey")
                and (hit("inventory", "problem_inventory") or hit("inventory", "inventory"))
                and r["status"] == "completed"
                and r["identity"] == "verified"
            ):
                ids.append(r["review_id"])
            blocked |= bool(json.loads(r["unresolved_json"])) or any(
                x["disposition"] in ("deferred", "partially_accepted")
                for x in json.loads(r["dispositions_json"])
            )
    return dict(completed=ids, blocked=blocked)


def observation(c: Connection, t: Selection, pid: str, vid: str) -> str | None:
    row = c.execute(
        "SELECT event_id FROM observations WHERE owner_uid=anrl_uid() AND project=? AND paper_id=? AND version_id=? AND event_id LIKE 'read:%' AND action='read' AND read_scope IN ('sections','full_text') ORDER BY rowid LIMIT 1",
        (t.label, pid, vid),
    ).fetchone()
    return row[0] if row else None


def dependencies(
    lib: Library, c: Connection, t: Validation, results: list[Row], rows: list[Row]
) -> tuple[list[Row], set[str]]:
    errors: set[str] = set()
    selectors = {}
    survey_read = False
    deps = []
    for index, r in enumerate(results):
        if r["summary"]["strict_problems"]:
            errors.update(x["kind"] for x in r["problems"] if x["strict"])
        if any(
            q["state"] != "verified"
            or not q["checked_version_id"]
            or q["detail"].get("locator_page_matches") is False
            or q["detail"].get("disagreement")
            for q in r["quotes"]
        ):
            errors.add("unverified_quote")
        versions = []
        for x in r["selectors"]:
            if not x.get("pinned") or x.get("error") or x.get("integrity") != "ok":
                errors.add("invalid_selector")
                continue
            pid, vid = x["paper_id"], x["version_id"]
            event = observation(c, t, pid, vid)
            if not event and not any(
                q["selector"] == x["selector"]
                and q["checked_version_id"] == vid
                and q["state"] == "verified"
                for q in r["quotes"]
            ):
                errors.add("unread")
                continue
            if not index and event:
                survey_read = True
            versions.append([pid, vid, x["digest"], event, (x.get("pin") or {}).get("label")])
            selectors[x["selector"]] = vid
        deps.append(
            dict(
                versions=versions,
                ids=r["resolution_observed"]["ids"],
                native=r.get("native_observed") or [],
                indexes=r["index_observed"],
            )
        )
    if not survey_read:
        errors.add("no_survey_read")
    found = re.findall(
        r"^[ \t]*(?:(?:#{1,6}|[-*+|]|\d+[.)])[ \t]*)?[*`_]*(P[0-9]+)\b", rows[1]["text"], re.M
    )
    cards = set(found)
    if len(found) != len(cards):
        errors.add("duplicate_cards")
    if (
        not cards
        or cards != set(t.cards)
        or any(not links or not set(links) <= set(selectors) for links in t.cards.values())
    ):
        errors.add("unlinked_cards")
    if t.mode == "patch" and (not t.changed_cards or not set(t.changed_cards) <= cards):
        errors.add("missing_changes")
    if t.material_gaps:
        errors.add("material_gaps")
    return deps, errors


def intact(
    lib: Library, c: Connection, t: Selection, deps: list[Row], verify: bool = False
) -> bool:
    for dep in deps:
        for key, pid in dep["ids"].items():
            if pid is None:
                continue
            row = c.execute(
                "SELECT paper_id FROM identifiers WHERE namespace=? AND value=?", key.split(":", 1)
            ).fetchone()
            if not row or row[0] != pid:
                return False
        if ds._stale_clearance(c, dep["indexes"]):
            return False
        for e in dep["native"]:
            if not native_text.served(lib, e["digest"], e["generation"], e["publication"]):
                return False
        for pid, vid, h, event, label in dep["versions"]:
            v = c.execute(
                "SELECT media_type,source,version_label FROM versions WHERE paper_id=? AND version_id=? AND digest=? AND integrity='ok'",
                (pid, vid, h),
            ).fetchone()
            if not v or (event and observation(c, t, pid, vid) != event):
                return False
            if label and (
                v[1] != "arxiv"
                or v[2] != label
                or c.execute(
                    "SELECT count(*) FROM versions WHERE paper_id=? AND source='arxiv' AND version_label=? AND digest IS NOT NULL",
                    (pid, label),
                ).fetchone()[0]
                != 1
            ):
                return False
            path = lib.archive.artifact_path(h, v[0])
            if not path.is_file() or (verify and hash_file(path) != h):
                return False
    return True


def history(c: Connection, t: Selection, ids: dict[str, str]) -> list[Row] | None:
    out = []
    for rid, fp in ids.items():
        r = c.execute(
            "SELECT task_id,top_hits_json,created_at,run_id,owner_uid FROM search_runs WHERE owner_uid=anrl_uid() AND project=? AND receipt_id=? AND mode='host' AND purpose='survey' AND claim_id IS NULL",
            (t.project, rid),
        ).fetchone()
        if not r or digest(list(r[:4])) != fp:
            return None
        out.append(
            dict(json.loads(r[1]), receipt_id=rid, recorded_at=r[2], run_id=r[3], owner_uid=r[4])
        )
    return out


def select(lib: Library, c: Connection, t: Selection) -> Row:
    ds._label(t.label)
    ds._cutoff(t.cutoff_date)
    scope = digest(t.scope.model_dump())
    result: Row = dict(
        library_id=t.library_id,
        scope_digest=scope,
        rule=RULE,
        seed=None,
        usable=None,
        parent=None,
        reasons=[],
        lineage=[],
        limitations=["Mechanical eligibility only; not owner approval or scientific verification."],
    )
    for r in c.execute(
        "SELECT * FROM dossiers WHERE project=? AND label=? AND kind='problem_inventory' AND confirmed=1 AND cutoff_date<=? ORDER BY revision DESC",
        (t.project, t.label, t.cutoff_date),
    ):
        if ds.pair_state(c, dict(r))[0] == "confirmed_pair":
            try:
                result["seed"] = pair(c, t, r["dossier_id"])[0]
            except LibraryError as exc:
                result["reasons"].append("seed_" + exc.code)
                continue
            break
    # what the next brief must name as its parent: the usable pair, else the confirmed seed
    anchor = result["parent"] = digest(result["seed"]) if result["seed"] else None
    rows = c.execute(
        "SELECT payload FROM autonomy_v1 WHERE owner_uid=anrl_uid() AND library=? AND project=? AND kind='validation' AND json_extract(payload,'$.label')=? ORDER BY rowid LIMIT ?",
        (t.library_id, t.project, t.label, t.scan_limit + 1),
    ).fetchall()
    if len(rows) > t.scan_limit:
        result.update(
            continuation={"scan_limit": t.scan_limit * 2}, reasons=["increase_scan_limit"]
        )
        return result
    tip = anchor
    for row in rows:
        v = json.loads(row[0])
        p = v["pair"]
        key = digest(p)
        if p["cutoff_date"] > t.cutoff_date:
            continue
        if v["scope_digest"] != scope or v["rule"] != RULE:
            result["reasons"].append("scope_or_rule_mismatch")
            if v["rule"] == RULE:  # the scope this lineage was built with
                frozen = lookup(c, t, "brief", v["run"]) or {}
                result["stored_scope"] = frozen.get("input", {}).get("scope")
            continue
        last = result["usable"]["key"] if result["usable"] else anchor
        if key != tip and tip != last and v["parent"] == last:
            result["reasons"].append("stale_suffix_rebased")
            result["lineage"] = (
                result["lineage"][: result["lineage"].index(last) + 1]
                if last in result["lineage"]
                else []
            )
            tip = last
        if key != tip and v["parent"] != tip:
            result["reasons"].append("divergent")
            continue
        if key != tip:
            tip = key
            result["lineage"].append(key)
        current = pair(c, t, p["inventory"]["dossier_id"])[0]
        review = reviews(c, t, p)
        if (
            current != p
            or review["blocked"]
            or history(c, t, v["receipts"]) is None
            or not intact(lib, c, t, v["deps"])
        ):
            result["reasons"].append("stale_or_blocked")
            continue
        result["usable"] = dict(
            key=key,
            pair=p,
            validation=v["operation_id"],
            receipts=v["receipts"],
            review=review,
            confirmed=p["confirmed"],
            cards=v["cards"],
        )
        if key == t.pin:
            break
    if t.pin and (not result["usable"] or result["usable"]["key"] != t.pin):
        result["usable"] = None
        result["reasons"].append("pin_unavailable")
    if result["usable"]:
        result["parent"] = result["usable"]["key"]
    else:
        result["reasons"].append("no_eligible_pair")
    return result


def plan(c: Connection, t: Brief, selection: Row) -> Row:
    u = selection["usable"]
    require(u and u["receipts"], "no_working_history")
    require(t.cutoff_date > u["pair"]["cutoff_date"], "later_cutoff_required")
    attempts = history(c, t, u["receipts"])
    if attempts is None:
        raise LibraryError("stale_history", "missing history")
    items, bounded = refresh._obligations(attempts, t.run, t.cutoff_date)
    stored = refresh._new_run_receipts(c, t.project, t.run)
    errors: list[Row] = []
    for item in items:
        refresh._status(item, stored, t.run, errors)
    return dict(
        library_id=t.library_id,
        selection="usable",
        base_pair=u["pair"],
        plan_id=digest(
            [
                RULE,
                t.library_id,
                t.project,
                t.label,
                selection["scope_digest"],
                u["key"],
                u["receipts"],
                t.run,
                t.cutoff_date,
            ]
        ),
        items=items,
        bounded=bounded,
        errors=errors,
        cited_versions=refresh._cited_versions(c, u["pair"]),
    )


def inspect(lib: Library, t: Selection) -> Row:
    check_target(lib, t)
    with lib.registry.read() as c:
        c.execute("BEGIN")
        s = select(lib, c, t)
        if isinstance(t, Brief) and t.mode == "refresh":
            refresh._segment("run", t.run)
            s["plan"] = plan(c, t, s)
        return s


def brief(c: Connection, lib: Library, t: Brief) -> tuple[Row, Row | None]:
    require(t.pin is None, "explicit_pin_not_writable")
    refresh._segment("run", t.run)
    s = select(lib, c, t)
    require("continuation" not in s, "increase_scan_limit")
    u = s["usable"]
    if s["parent"] != t.parent:
        raise LibraryError(
            "stale_parent", f"parent must be {json.dumps(s['parent'])}, as select_working_pair says"
        )
    if "scope_or_rule_mismatch" in s["reasons"]:
        raise LibraryError(
            "scope_mismatch",
            f"this label was built with another scope or rule; stored scope: "
            f"{json.dumps(s.get('stored_scope'), ensure_ascii=False)}",
        )
    require(t.mode == "build" or u, "eligible_parent_required")
    if t.mode == "patch":
        require(not t.routes and t.cutoff_date == u["pair"]["cutoff_date"], "patch_scope")
    if t.mode == "build":
        require(t.routes, "no_required_routes")
    for route in t.routes:
        require(route.task_id.startswith(t.run + "/"), "wrong_run")
    plan_id = plan(c, t, s)["plan_id"] if t.mode == "refresh" else None
    return dict(
        input=Brief.model_validate({k: getattr(t, k) for k in Brief.model_fields}).model_dump(
            exclude={"scan_limit"}
        ),
        plan_id=plan_id,
    ), u


def freeze(lib: Library, t: Brief) -> Row:
    with lib.registry.write() as c:
        check_target(lib, t)
        value, _ = brief(c, lib, t)
        if not lookup(c, t, "brief", t.run, digest(value)):
            require(not refresh._new_run_receipts(c, t.project, t.run), "run_already_started")
            record(c, t, "brief", t.run, digest(value), value)
        return dict(library_id=t.library_id, brief_id=digest(value), plan_id=value["plan_id"])


def coverage(
    c: Connection, t: Validation, selection: Row, u: Row | None, errors: set[str]
) -> dict[str, str]:
    ids = dict(u["receipts"]) if u and t.mode != "build" else {}
    if t.mode == "patch":
        return ids
    ok = []
    for r in c.execute(
        "SELECT task_id,top_hits_json,created_at,run_id,receipt_id FROM search_runs WHERE owner_uid=anrl_uid() AND project=? AND mode='host' AND purpose='survey' AND claim_id IS NULL AND substr(task_id,1,?)=? ORDER BY rowid",
        (t.project, len(t.run) + 1, t.run + "/"),
    ):
        a = json.loads(r[1])
        ids[r[4]] = digest(list(r)[:4])
        if a["cutoff_date"] == t.cutoff_date and a["status"] == "ok":
            ok.append(a)
        if a["cutoff_date"] > t.cutoff_date:
            errors.add("future_receipt")
    if not any(refresh._end(a) >= refresh._year(t.cutoff_date) for a in ok):
        errors.add("missing_history")
    for route in t.routes:
        if not any(all(a.get(k) == v for k, v in route.model_dump().items()) for a in ok):
            errors.add("open_route")
    if t.mode == "refresh":
        p = plan(c, t, selection)
        if p["errors"] or not p["items"] or any(i["status"] != "answered" for i in p["items"]):
            errors.add("open_replay")
    return ids


def validate(lib: Library, t: Validation) -> Row:
    check_target(lib, t)
    fp = digest(t.model_dump(exclude={"scan_limit"}))
    with lib.registry.read() as c:
        c.execute("BEGIN")
        old = lookup(c, t, "validation", t.operation_id, fp)
        if old:
            return old
        p, rows = pair(c, t, t.inventory_id, True)
        require(
            p["survey"]["dossier_id"] == t.survey_id and p["cutoff_date"] == t.cutoff_date,
            "wrong_pair",
        )
        value, _ = brief(c, lib, t)
        require(lookup(c, t, "brief", t.run, digest(value)), "brief_required")
    cache = IndexCache(
        lib, mode="available_index", deadline_s=CHECKPOINT_DEADLINE_S, checkpoint=True
    )
    results = [
        audit.audit_text(
            lib, r["text"], name=r["kind"], project=t.label, cache=cache, checkpoint=True
        )
        for r in rows
    ]
    with lib.registry.read() as c:
        deps, errors = dependencies(lib, c, t, results, rows)
        if not intact(lib, c, t, deps, True):
            errors.add("archive_changed")
    with lib.registry.write() if t.commit else lib.registry.read() as c:
        if not t.commit:
            c.execute("BEGIN")
        check_target(lib, t)
        old = lookup(c, t, "validation", t.operation_id, fp)
        if old:
            return old
        require(pair(c, t, t.inventory_id, True)[0] == p, "stale_pair")
        current, u = brief(c, lib, t)
        require(current == value and lookup(c, t, "brief", t.run, digest(value)), "replan")
        for r in results:
            ds._fresh(lib, c, r, True)
        if not intact(lib, c, t, deps):
            errors.add("stale_dependency")
        selection = select(lib, c, t)
        receipts = coverage(c, t, selection, u, errors)
        review = reviews(c, t, p)
        if review["blocked"]:
            errors.add("review_blocked")
        if u and u["key"] == digest(p):
            errors.add("already_selected")
        out = dict(
            library_id=t.library_id,
            label=t.label,
            operation_id=t.operation_id,
            rule=RULE,
            scope_digest=selection["scope_digest"],
            parent=t.parent,
            mode=t.mode,
            run=t.run,
            pair=p,
            key=digest(p),
            cards=t.cards,
            changed_cards=t.changed_cards,
            deps=deps,
            receipts=receipts,
            review=review,
            reasons=sorted(errors),
            eligible=not errors,
            committed=t.commit and not errors,
        )
        if out["committed"]:
            record(c, t, "validation", t.operation_id, fp, out)
            chosen = select(lib, c, t)
            require("continuation" not in chosen, "increase_scan_limit")
            require(
                chosen["usable"] and chosen["usable"]["validation"] == t.operation_id, "divergent"
            )
        return out
