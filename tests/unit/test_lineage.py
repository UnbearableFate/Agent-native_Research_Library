import pytest

from agent_native_research_library import (
    dossiers,
    retrieval,
    search_receipts,
)
from agent_native_research_library import (
    draft_ops as d,
)
from agent_native_research_library import (
    working as w,
)
from tests.unit.test_native_evidence import v3_bytes as v3_bytes
from tests.unit.test_native_extraction import ingest
from tests.unit.test_refresh_plan import rec
from tests.unit.test_save_pair import LABEL, inventory_of
from tests.unit.test_working import operator as operator

DAY = "2026-01-01"


def setup(lib):
    key = lib.registry.library_id()
    d.install(lib, key)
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
        inventory_of(txt, extra=f"## P01 test {n}"),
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
    with lib.registry.write() as c:
        c.execute("DELETE FROM search_runs")
    assert not w.inspect(lib, w.Selection(**common))["usable"]
