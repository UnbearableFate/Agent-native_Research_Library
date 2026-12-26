"""Managed metadata search, tested with a real registry, ledger and disposable index."""

import json

import pytest
import yaml

from agent_native_research_library import search_index, text_index
from agent_native_research_library.acquisition import ledger
from agent_native_research_library.acquisition.local import PAGE_BYTES, local
from agent_native_research_library.acquisition.registration import Group, screen
from agent_native_research_library.errors import LibraryError
from tests.unit.test_acquisition import grant as grant
from tests.unit.test_acquisition import start


@pytest.fixture
def prefill(lib, grant):
    cfg = yaml.safe_load(grant.read_text())
    cfg["research"]["workflows"]["research-prefill"] = dict(min_papers=1)
    grant.write_text(yaml.safe_dump(cfg))
    ledger.install(lib, lib.registry.library_id())
    scope = ledger.Scope(workflow="research-prefill", question="topic", cutoff="2024-04-01")
    return ledger.open_run(lib, "host", "prepare", "x", scope)


def add(lib, rows):
    with lib.registry.write() as db:
        db.executemany(
            "INSERT INTO papers(paper_id,title,abstract,first_public_date,created_at,updated_at) "
            "VALUES(?,?,?,?,'a','a')",
            rows,
        )


def test_exact_pages_are_live_and_only_grow_with_matches(lib, prefill):
    add(lib, [(f"m{i:03}", f"JEPA {i}", None, None) for i in range(112)])
    add(lib, [(f"n{i}", "not JEPAesque", None, None) for i in range(100)])
    with lib.registry.write() as db:
        db.executemany(
            "INSERT INTO identifiers(paper_id,namespace,value,provenance,created_at) "
            "VALUES(?,?,?,'fixture','a')",
            [(f"m{i:03}", "local", f"{i:064x}") for i in range(7)]
            + [(f"m{i:03}", "arxiv", f"2301.{i:05}") for i in range(7, 111)],
        )

    def pages():
        cursor = None
        seen = []
        calls = 0
        while True:
            out = local(lib, prefill, "JEPA", after=cursor)
            assert out["mode"] == "exact" and out["coverage"]["as_of"]
            assert len(json.dumps(out["results"]).encode()) <= PAGE_BYTES
            seen.extend(out["results"])
            calls += 1
            cursor = out["next_after"]
            if not cursor:
                break
        assert calls == 3
        return seen

    first = pages()
    assert [x["paper_id"] for x in first] == [f"m{i:03}" for i in range(112)]
    assert first[-1]["unresolved"] and first[-1]["identifier"] is None
    local_ids = [x["identifier"] for x in first[:7]]
    assert all(i.startswith("local:") for i in local_ids)
    add(lib, [(f"x{i}", "unrelated", None, None) for i in range(900)])
    search_index.sync_papers(lib)
    assert pages() == first
    group = Group(basis="title_match", reason="JEPA", items=local_ids)
    assert screen(lib, prefill, [group])["registered"] == 7
    assert [x["in_run"] for x in local(lib, prefill, "jepa", limit=8)["results"]] == [True] * 7 + [
        False
    ]


def test_exact_phrase_rechecks_registry_and_rejects_stale_cursor(lib, prefill):
    add(
        lib,
        [
            ("a", "The last", "word", None),
            ("b", "last of the word", "not the last wording", None),
            ("c", "The LAST-word (2023)", None, "2023"),
            ("d", "last word", None, "2024-04-02"),
            ("e", "last word", None, None),
            ("f", "local", "before the last word", "2024-04"),
            ("g", "unrelated", None, None),
        ],
    )
    with lib.registry.write() as db:
        db.execute(
            "INSERT INTO identifiers(paper_id,namespace,value,provenance,created_at) "
            "VALUES('e','arxiv','2201.12345','fixture','a')"
        )
    lib.registry.mark_withdrawn("arxiv", "2201.12345", "fixture")
    fallback = local(lib, prefill, '"last word"')
    assert fallback["coverage"]["source"] == "registry"
    assert [r["paper_id"] for r in fallback["results"]] == ["c", "f"]
    assert "last word" in fallback["results"][1]["fragment"]
    search_index.sync_papers(lib)
    assert local(lib, prefill, "last word")["results"] == fallback["results"]
    assert not local(lib, prefill, 'last" OR "word')["results"]
    cursor = local(lib, prefill, "last word", limit=1)["next_after"]
    with pytest.raises(LibraryError, match="invalid cursor"):
        local(lib, prefill, "word", after=cursor)
    with lib.registry.write() as db:
        db.execute("UPDATE papers SET abstract='gone' WHERE paper_id='f'")
        db.execute("UPDATE papers SET abstract='last word' WHERE paper_id IN ('a','g')")
    lagged = local(lib, prefill, "last word", after=cursor)
    assert [r["paper_id"] for r in lagged["results"]] == ["g"]
    assert lagged["next_after"] is None and "paper_index_lag" in lagged["coverage"]["gaps"]
    assert [r["paper_id"] for r in local(lib, prefill, "last word")["results"]] == ["a", "c", "g"]


def test_prefill_never_opens_bodies_and_does_not_hold_ledger_during_encoding(
    lib, prefill, monkeypatch
):
    add(lib, [("a", "Orchid", None, None), ("b", "Plant", "Another orchid", None)])
    search_index.sync_papers(lib)
    search_index.sync_vectors(lib)
    with search_index._writer(lib) as conn:
        search_index._replace(conn, "chunk", "doc", "hash", "liverwort", [{"text": "liverwort"}])

    def forbidden(*args, **kwargs):
        pytest.fail("body access in Prefill")

    monkeypatch.setattr(text_index, "matches", forbidden)
    monkeypatch.setattr(search_index, "native_passage", forbidden)
    assert not local(lib, prefill, "liverwort")["results"]
    with_vectors = local(lib, prefill, "Orchid", mode="ranked")
    assert with_vectors["legs"]["paper_vectors"]["papers_without_vector"] == 0

    def unavailable(*args, **kwargs):
        with ledger.transaction(lib) as c:
            assert not ledger.access(lib, c, prefill)["closed"]
        raise LibraryError("embedding_unavailable", "offline")

    monkeypatch.setattr(lib, "encode", unavailable)
    ranked = local(lib, prefill, "Orchid", mode="ranked", top_k=1)
    assert ranked["legs"]["paper_vectors"]["reason"] == "embedding_unavailable"
    assert ranked["truncated"] and "next_after" not in ranked and "total" not in ranked
    assert ranked["results"][0]["paper_id"] == "a"
    assert not local(lib, prefill, "liverwort", mode="ranked")["results"]
    monkeypatch.setattr(lib, "encode", forbidden)
    lib.cfg.ragflow.enabled = False
    lib.cfg.config_file.write_text(
        yaml.safe_dump(lib.cfg.model_dump(mode="json", exclude={"agents", "research"}))
    )
    assert len(local(lib, prefill, "Orchid", mode="ranked")["results"]) == 2


def test_failed_checks_never_unlock_screening(lib, prefill, monkeypatch):
    for query in ("", "  ", "!?-"):
        with pytest.raises(LibraryError, match="invalid query"):
            local(lib, prefill, query)
    for kwargs in [
        dict(top_k=1),
        dict(mode="ranked", after=""),
        dict(mode="ranked", limit=1),
        dict(limit=101),
        dict(mode="ranked", top_k=51),
    ]:
        with pytest.raises(LibraryError, match="invalid page"):
            local(lib, prefill, "term", **kwargs)

    def stop(*args, **kwargs):
        ledger.control(lib, prefill, "pause")
        return [], {}, {}

    monkeypatch.setattr(search_index, "paper_matches", stop)
    with pytest.raises(LibraryError, match="not running"):
        local(lib, prefill, "term")
    with ledger.transaction(lib) as c:
        assert not ledger.access(lib, c, prefill)["local"]
    ledger.control(lib, prefill, "resume")


def test_byte_limit_never_skips_a_match(lib, prefill):
    add(lib, [(f"x{i:03}", "marker " + "猫" * 700, "a" * 10000, None) for i in range(30)])
    got = []
    cursor = None
    while True:
        page = local(lib, prefill, "marker", limit=100, after=cursor)
        assert len(json.dumps(page["results"]).encode()) < PAGE_BYTES
        assert len(page["results"]) < 30
        got += [r["paper_id"] for r in page["results"]]
        cursor = page["next_after"]
        if not cursor:
            break
    assert got == [f"x{i:03}" for i in range(30)]
    assert local(lib, prefill, "marker", mode="ranked", top_k=50)["truncated"]


def test_research_defaults_to_local_paper_search(lib, prefill):
    run = start(lib)
    add(lib, [("one", "uncommon term", None, None), ("late", "term", None, "2025-03")])
    degraded = local(lib, run, "term")
    assert degraded["legs"]["registry"]["count"] == 1
    assert degraded["results"][0]["paper_id"] == "one"
    assert "no_search_index" in degraded["coverage"]["gaps"]
    search_index.sync_papers(lib)
    result = local(lib, run, "term")
    assert result["mode"] == "ranked" and result["level"] == "paper"
    assert result["legs"]["dense"]["reason"] == "local_only"
    assert [row["paper_id"] for row in result["results"]] == ["one"]
    assert "next_after" not in result
    with ledger.transaction(lib) as c:
        (event,) = c.execute(
            "SELECT payload FROM events WHERE run=? AND kind='local' ORDER BY rowid DESC LIMIT 1",
            (run,),
        )
        assert json.loads(event[0])["coverage"] == result["coverage"]
