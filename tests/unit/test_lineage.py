import pytest

from agent_native_research_library import (
    dossiers,
    research_reviews,
    retrieval,
    search_receipts,
)
from agent_native_research_library import (
    working as w,
)
from agent_native_research_library.errors import LibraryError
from tests.unit.test_native_evidence import v3_bytes as v3_bytes
from tests.unit.test_native_extraction import ingest
from tests.unit.test_refresh_plan import rec
from tests.unit.test_save_pair import LABEL, inventory_of
from tests.unit.test_working import operator as operator

DAY = "2026-01-01"


def setup(lib):
    key = lib.registry.library_id()
    common = dict(
        library_id=key,
        project="survey",
        label=LABEL,
        scope=dict(baseline="x", setting="s", questions=["q"], inclusions=[], exclusions=[]),
        cutoff_date=DAY,
    )
    brief = dict(
        **common,
        mode="build",
        run="A",
        parent=None,
        routes=[dict(task_id="A/main", query="Muon optimizer", source="arxiv")],
    )
    w.freeze(lib, w.Brief(**brief))
    return common, brief


def draft(lib, brief, txt, n=0):
    out = dossiers.save_pair(
        lib,
        LABEL,
        txt,
        inventory_of(txt).replace("P01 exploratory.", f"## P01 test {n}"),
        cutoff_date=DAY,
        expected_survey=int(bool(n)),
        expected_inventory=n,
        project="survey",
        task_id=brief["run"] + "/main",
    )
    selectors = w.audit.audit_text(lib, txt, name="s", project=LABEL, evidence_mode="local_only")[
        "selectors"
    ]
    return w.Validation(
        **brief,
        operation_id="valid" + str(n),
        survey_id=out["survey"]["dossier_id"],
        inventory_id=out["inventory"]["dossier_id"],
        cards={"P01": [x["selector"] for x in selectors]},
        changed_cards=["P01"],
        material_gaps=[],
        commit=True,
    )


def test_a_refused_brief_names_what_it_needs(lib, operator, v3_bytes):
    common, brief = setup(lib)
    v = ingest(lib, v3_bytes)
    retrieval.read_paper(
        lib, v["paper_id"], version_id=v["version_id"], project=LABEL, source="native"
    )
    search_receipts.record_many(lib, "survey", [rec("one", "A/main", cutoff=DAY)])
    assert w.validate(lib, draft(lib, brief, "Survey arxiv:2402.12345v3"))["committed"]
    parent = w.inspect(lib, w.Selection(**common))["parent"]
    new = brief | dict(run="B", routes=[dict(brief["routes"][0], task_id="B/main")])
    with pytest.raises(LibraryError, match=f'parent must be "{parent}"'):
        w.freeze(lib, w.Brief(**new))
    scope = common["scope"] | dict(questions=["q", "another"])
    with pytest.raises(
        LibraryError, match=r'stored scope: \{"baseline": "x", .*"questions": \["q"\]'
    ):
        w.freeze(lib, w.Brief(**new | dict(scope=scope)))
    assert w.freeze(lib, w.Brief(**new | dict(parent=parent)))["brief_id"]


def test_foreign_seed(lib, operator):
    common, _ = setup(lib)
    txt = "# Survey"
    s = dossiers.save_dossier(
        lib, LABEL, "survey", txt, cutoff_date=DAY, confirmed=True, checkpoint=True
    )
    dossiers.save_dossier(
        lib,
        LABEL,
        "problem_inventory",
        inventory_of(txt),
        cutoff_date=DAY,
        confirmed=True,
        checkpoint=True,
        project="survey",
        base_survey=f"{s['revision']}:{s['digest']}",
    )
    out = w.inspect(lib, w.Selection(**common))
    assert not out["seed"] and "seed_invalid_project_or_digest" in out["reasons"]


@pytest.mark.parametrize("case", ["empty", "unread", "unpinned", "valid", "no_history"])
def test_lineage(lib, operator, case, v3_bytes):
    common, brief = setup(lib)
    v = ingest(lib, v3_bytes)
    txt = "Survey arxiv:2402.12345v3" if case != "empty" else "empty"
    if case == "unpinned":
        txt = txt[:-2]
    if case != "unread":
        retrieval.read_paper(
            lib, v["paper_id"], version_id=v["version_id"], project=LABEL, source="native"
        )
    if case != "no_history":
        search_receipts.record_many(lib, "survey", [rec("one", "A/main", cutoff=DAY)])
    t = draft(lib, brief, txt)
    result = w.validate(lib, t)
    if case != "valid":
        assert not result["committed"] and result["reasons"]
        return
    assert result["committed"], result["reasons"]
    assert w.validate(lib, t) == result
    s = w.inspect(lib, w.Selection(**common))
    assert not s["seed"] and s["usable"]["key"] == result["key"]
    patch = dict(**common, mode="patch", parent=result["key"], routes=[], run="B")
    w.freeze(lib, w.Brief(**patch))
    new = w.validate(lib, draft(lib, patch, txt, 1))
    assert new["committed"]
    s = w.inspect(lib, w.Selection(**common))
    assert s["usable"]["key"] == new["key"]
    future = w.Brief(
        **(
            common
            | dict(cutoff_date="2026-02-01", mode="refresh", parent=new["key"], routes=[], run="C")
        )
    )
    assert w.inspect(lib, future)["plan"]["items"][0]["status"] == "pending"
    assert w.inspect(lib, w.Selection(**common, scan_limit=1))["continuation"]["scan_limit"] == 2
    research_reviews.record_review(
        lib,
        project="survey",
        inputs=[
            dict(name=k + ".md", digest=new["pair"][k]["digest"]) for k in ("survey", "inventory")
        ],
        status="not_completed",
        session_model="model",
        reason="late finding",
        unresolved=["bad locator"],
    )
    assert w.inspect(lib, w.Selection(**common))["usable"]["key"] == result["key"]
    fix = patch | dict(run="D")
    w.freeze(lib, w.Brief(**fix))
    third = w.validate(lib, draft(lib, fix, txt, 2))
    assert third["committed"]
    assert w.inspect(lib, w.Selection(**common))["usable"]["key"] == third["key"]
    with lib.registry.write() as c:
        c.execute("DELETE FROM search_runs")
    assert not w.inspect(lib, w.Selection(**common))["usable"]
