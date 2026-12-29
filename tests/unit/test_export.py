"""ARS Material Passport / BibTeX exporter (offline; the upstream validator is a local clone)."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from agent_native_research_library import cli
from agent_native_research_library.export import cli as export_cli
from agent_native_research_library.export import passport as passport_mod
from agent_native_research_library.export.bibtex import (
    bibtex_entry,
    entry_type,
    escape_text,
    format_author,
    protect_title,
    render_bibtex,
)
from agent_native_research_library.export.fileio import write_new_file_atomic, write_text_atomic
from agent_native_research_library.export.model import (
    ExportError,
    SelectionParams,
    assign_citation_keys,
    evaluate,
    normalize_doi,
    parse_author,
    select_candidates,
)
from agent_native_research_library.export.passport import (
    ExportValidationError,
    export_passport,
)
from agent_native_research_library.export.validate import run_validator
from agent_native_research_library.library import Library
from agent_native_research_library.schemas import Namespace, PaperIdentifier, PaperRecord
from agent_native_research_library.storage import hash_file
from tests.conftest import FakeRagflow, make_pdf

# ----------------------------------------------------------------------------- upstream clones
_CANDIDATES = [
    *(Path(p) for p in os.environ.get("ARS_ROOT", "").split(os.pathsep) if p),
    Path("/tmp/claude-1056/s/719310703428/scratchpad/ars/ars/repo"),
    Path(
        "/tmp/claude-1056/s/719310703428/scratchpad/ars/codex/repo/skills/academic-research-suite/ars"
    ),
]


def _upstream_roots() -> list[Path]:
    return [p for p in _CANDIDATES if (p / "scripts/check_literature_corpus_schema.py").is_file()]


def _validator_python_ok() -> bool:
    # the upstream validator needs pyyaml, jsonschema and ruamel.yaml in the test interpreter
    import importlib.util as u

    return all(u.find_spec(m) for m in ("yaml", "jsonschema", "ruamel"))


needs_upstream = pytest.mark.skipif(
    not _upstream_roots() or not _validator_python_ok(),
    reason="upstream ARS clone or its python deps (jsonschema, ruamel.yaml) unavailable; "
    "set ARS_ROOT to an `ars` dir with scripts/check_literature_corpus_schema.py",
)


# ----------------------------------------------------------------------------- seeding
def add_paper(
    lib: Library,
    *idents: tuple[Namespace, str],
    title: str | None,
    authors: list[str],
    year: int | None,
    venue: str | None = None,
    abstract: str | None = None,
    pdf: bool = False,
    project: str | None = None,
    observed_at: str | None = None,
) -> str:
    rec = PaperRecord(
        identifiers=[PaperIdentifier(namespace=n, value=v) for n, v in idents],
        title=title,
        authors=authors,
        year=year,
        venue=venue,
        abstract=abstract,
        source="test",
    )
    pid = lib.registry.upsert_paper(rec, "test").paper_id
    # second-resolution timestamps would tie: spread creation order so it is deterministic
    with lib.registry.write() as c:
        n = c.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        c.execute(
            "UPDATE papers SET created_at=? WHERE paper_id=?", (f"2026-01-01T00:00:{n:02d}Z", pid)
        )
    if pdf:
        src = lib.tmp_dir() / f"{pid}.part"
        src.write_bytes(make_pdf(pid))
        digest = hash_file(src)
        archived, _ = lib.archive.adopt(src, digest)
        vid = lib.registry.ensure_pending_version(pid, "test", "v1", None, {})
        lib.registry.attach_artifact(
            vid,
            digest=digest,
            path=str(archived),
            size=archived.stat().st_size,
            final_url="",
            retrieved_at="2026-01-02T03:04:05Z",
            warnings=[],
            license_=None,
        )
    if project:
        lib.registry.record_observation(
            f"cited:{pid}:{project}",
            action="cited",
            paper_id=pid,
            project=project,
            observed_at=observed_at,
        )
    return pid


@pytest.fixture
def papers(lib: Library) -> dict[str, str]:
    ns = Namespace
    p: dict[str, str] = {}
    p["A"] = add_paper(
        lib,
        (ns.ARXIV, "2402.12345"),
        title="Attention Is All You Need",
        authors=["Ashish Vaswani", "Noam Shazeer"],
        year=2017,
        abstract="The dominant sequence transduction models...",
        pdf=True,
        project="proj1",
        observed_at="2026-03-01T00:00:00Z",
    )
    p["B"] = add_paper(
        lib,
        (ns.DOI, "10.1234/abc_def"),
        title="Deep Learning & BERT: 50% Gains in $x_1$",
        authors=["Yann LeCun", "van der Berg, Jan", "World Health Organization"],
        year=2020,
        venue="Proceedings of NeurIPS",
        project="proj1",
        observed_at="2026-05-01T00:00:00Z",
    )
    p["C"] = add_paper(  # same author/year/first word as A -> key collision
        lib,
        (ns.ARXIV, "2401.00001"),
        title="Attention Mechanisms Revisited",
        authors=["Ashish Vaswani"],
        year=2017,
    )
    p["D"] = add_paper(  # no authors
        lib, (ns.OPENALEX, "W1"), title="No Authors Here", authors=[], year=2020
    )
    p["E"] = add_paper(  # no title and no year
        lib, (ns.S2, "abc123"), title=None, authors=["Some Author"], year=None
    )
    p["F"] = add_paper(
        lib,
        (ns.DOI, "10.5555/j.1"),
        title="Learning Journals",
        authors=["Émilie du Châtelet"],
        year=2019,
        venue="Nature Machine Intelligence",
    )
    return p


def read_yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


# ----------------------------------------------------------------------------- pure helpers
def test_parse_author_forms() -> None:
    assert parse_author("Ashish Vaswani") == {"family": "Vaswani", "given": "Ashish"}
    assert parse_author("van der Berg, Jan") == {"family": "van der Berg", "given": "Jan"}
    assert parse_author("Ludwig van Beethoven") == {"family": "van Beethoven", "given": "Ludwig"}
    assert parse_author("Martin Luther King Jr.") == {
        "family": "King",
        "given": "Martin Luther",
        "suffix": "Jr.",
    }
    assert parse_author("OpenAI") == {"literal": "OpenAI"}  # a single token is not split
    assert parse_author("Google Research") == {"literal": "Google Research"}
    assert parse_author("Stanford University") == {"literal": "Stanford University"}
    assert parse_author("   ") is None and parse_author("et al.") is None


def test_evaluate_uses_upstream_reason_codes() -> None:
    assert evaluate("T", ["A B"], 2020).eligible
    assert evaluate("T", [], 2020).reason == "authors_unparseable"
    assert evaluate("T", ["A B"], None).reason == "year_unparseable"
    b = evaluate(None, ["A B"], None)
    assert b.reason == "missing_required_field" and b.missing == ["title", "year"]
    assert evaluate("T", ["A B"], 20).reason == "invalid_field_format"
    assert evaluate("T", ["A B"], True).reason == "invalid_field_format"  # bool is not a year


def test_normalize_doi() -> None:
    assert normalize_doi("https://doi.org/10.1234/Abc") == "10.1234/Abc"
    assert normalize_doi("doi:10.1234/x") == "10.1234/x"
    assert normalize_doi("not-a-doi") is None and normalize_doi(None) is None


# ----------------------------------------------------------------------------- keys
def test_citation_keys_are_deterministic_with_collision_suffixes(
    lib: Library, papers: dict[str, str]
) -> None:
    k1 = assign_citation_keys(lib)
    k2 = assign_citation_keys(lib)
    assert k1 == k2
    assert k1[papers["A"]] == "vaswani2017attention"
    assert k1[papers["C"]] == "vaswani2017attentiona"  # later paper gets the suffix
    assert k1[papers["B"]] == "lecun2020deep"  # first author's family + year + first title word
    assert papers["D"] not in k1 and papers["E"] not in k1  # ineligible: no key, no placeholder
    assert all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_:-]*", k) for k in k1.values())
    assert len(set(k1.values())) == len(k1)
    assert k1[papers["F"]] == "duchatelet2019learning"  # accents folded, particles kept in family


def test_key_is_independent_of_the_exported_subset(lib: Library, papers: dict[str, str]) -> None:
    only_c = select_candidates(lib, SelectionParams(paper_ids=[papers["C"]]))
    assert [c.paper_id for c in only_c.candidates] == [papers["C"]]
    keys = assign_citation_keys(lib)
    assert keys[papers["C"]] == "vaswani2017attentiona"  # same key even when A is not exported


# ----------------------------------------------------------------------------- passport
def _export(lib: Library, tmp_path: Path, params: SelectionParams, **kw: Any) -> Any:
    kw.setdefault("validate", False)
    return export_passport(lib, params, tmp_path / "exports", **kw)


def test_explicit_list_exports_complete_set_and_rejects_with_allowed_reasons(
    lib: Library, papers: dict[str, str], tmp_path: Path
) -> None:
    ids = [papers[k] for k in "ABCDEF"] + ["arxiv:9999.99999", "doi:10.1/unknown"]
    res = _export(lib, tmp_path, SelectionParams(paper_ids=ids))
    corpus = read_yaml(res.files["passport"])["literature_corpus"]
    assert [e["citation_key"] for e in corpus] == sorted(e["citation_key"] for e in corpus)
    assert {e["title"] for e in corpus} == {
        "Attention Is All You Need",
        "Deep Learning & BERT: 50% Gains in $x_1$",
        "Attention Mechanisms Revisited",
        "Learning Journals",
    }
    log = read_yaml(res.files["rejection_log"])
    by_source = {r["source"]: r for r in log["rejected"]}
    assert by_source[papers["D"]]["reason"] == "authors_unparseable"
    assert by_source[papers["D"]]["missing_fields"] == ["authors"]
    assert by_source[papers["E"]]["reason"] == "missing_required_field"
    assert by_source[papers["E"]]["missing_fields"] == ["title", "year"]
    assert by_source["arxiv:9999.99999"]["reason"] == "other"  # `other` requires detail
    assert by_source["arxiv:9999.99999"]["detail"]
    allowed = {
        "missing_required_field", "invalid_field_format", "duplicate_citation_key",
        "unresolvable_source_pointer", "year_unparseable", "authors_unparseable",
        "adapter_error", "other",
    }  # fmt: skip
    assert {r["reason"] for r in log["rejected"]} <= allowed
    assert log["summary"] == {"total_input": 8, "total_accepted": 4, "total_rejected": 4}
    m = json.loads(res.files["manifest"].read_text())
    assert m["selection"]["complete_enumeration"] is True  # no top-K truncation
    assert sorted(m["included_paper_ids"]) == sorted(papers[k] for k in "ABCF")
    omitted = {o.get("paper_id") or o["requested_id"]: o["reason"] for o in m["omitted"]}
    assert omitted[papers["E"]] == "missing_required_field" and len(omitted) == 4
    assert m["validation"]["status"] == "not_run"  # validation was disabled explicitly


def test_no_fabricated_fields(lib: Library, papers: dict[str, str], tmp_path: Path) -> None:
    res = _export(lib, tmp_path, SelectionParams(paper_ids=[papers[k] for k in "ABF"]))
    corpus = {e["citation_key"]: e for e in read_yaml(res.files["passport"])["literature_corpus"]}
    a = corpus["vaswani2017attention"]
    b = next(e for e in corpus.values() if e["title"].startswith("Deep Learning"))
    f = corpus["duchatelet2019learning"]
    # archived paper: a real file URI, acquisition fields present and true
    assert a["source_pointer"].startswith("file://") and a["source_acquired"] is True
    assert Path(a["source_acquisition_path"]).is_file()
    assert a["source_acquisition_date"] == "2026-01-02T03:04:05Z"
    assert a["arxiv_id"] == "2402.12345" and "doi" not in a and "venue" not in a
    assert a["abstract"] == "The dominant sequence transduction models..."
    assert a["tags"] == ["proj1"]
    # metadata-only paper: honest false, no acquisition path/date, public pointer
    assert b["source_acquired"] is False and b["description_last_audit"] == "none"
    assert "source_acquisition_path" not in b and "source_acquisition_date" not in b
    assert (
        b["source_pointer"] == "https://doi.org/10.1234/abc_def" and b["doi"] == "10.1234/abc_def"
    )
    assert "abstract" not in b and "arxiv_id" not in b and "tags" in b
    assert b["authors"] == [
        {"family": "LeCun", "given": "Yann"},
        {"family": "van der Berg", "given": "Jan"},
        {"literal": "World Health Organization"},
    ]
    # nothing is claimed about verification or the item type
    for e in (a, b, f):
        assert e["source_verified_against_original"] is False
        assert e["source_verification_method"] == "none"
        assert e["venue_type"] == "unknown" and e["venue_type_provenance"] == "unknown"
        assert e["obtained_via"] == "other" and e["adapter_name"]
        assert "user_notes" not in e and "contamination_signals" not in e
    assert f["venue"] == "Nature Machine Intelligence" and "tags" not in f
    assert f["source_pointer"] == "https://doi.org/10.5555/j.1"


def test_no_abstract_option(lib: Library, papers: dict[str, str], tmp_path: Path) -> None:
    res = _export(lib, tmp_path, SelectionParams(paper_ids=[papers["A"]]), include_abstract=False)
    assert "abstract" not in read_yaml(res.files["passport"])["literature_corpus"][0]


def test_missing_archive_file_is_metadata_only_with_warning(
    lib: Library, papers: dict[str, str], tmp_path: Path
) -> None:
    ver = lib.registry.versions_of(papers["A"])[0]
    os.chmod(ver["path"], 0o600)
    Path(ver["path"]).unlink()
    res = _export(lib, tmp_path, SelectionParams(paper_ids=[papers["A"]]))
    e = read_yaml(res.files["passport"])["literature_corpus"][0]
    assert e["source_acquired"] is False and e["source_pointer"].startswith("https://arxiv.org/")
    assert any("missing on disk" in w for w in res.manifest["warnings"])


def test_identifier_less_fallback_pointer(lib: Library, tmp_path: Path) -> None:
    pid = add_paper(
        lib, (Namespace.LOCAL, "ab" * 32), title="Local Only", authors=["Pat Smith"], year=2021
    )
    res = _export(lib, tmp_path, SelectionParams(paper_ids=[pid]))
    e = read_yaml(res.files["passport"])["literature_corpus"][0]
    assert e["source_pointer"] == f"research-library://paper/{pid}"


@needs_upstream
def test_passport_validates_with_real_upstream_validator(
    lib: Library, papers: dict[str, str], tmp_path: Path
) -> None:
    roots = _upstream_roots()
    ids = [papers[k] for k in "ABCDEF"] + ["arxiv:9999.99999"]
    res = export_passport(
        lib,
        SelectionParams(paper_ids=ids),
        tmp_path / "exports",
        ars_roots=roots,
        validator_python=sys.executable,
        bibtex=True,
    )
    v = res.manifest["validation"]
    assert v["status"] == "passed" and len(v["results"]) == len(roots)
    for r in v["results"]:
        assert r["ok"] and r["returncode"] == 0
        assert r["argv"][1].endswith("scripts/check_literature_corpus_schema.py")
        assert set(r["upstream"]["schemas_blake2b"]) == {"literature_corpus_entry", "rejection_log"}
    # the validation result is part of the manifest on disk
    on_disk = json.loads(res.files["manifest"].read_text())
    assert on_disk["validation"]["status"] == "passed"
    assert res.files["bibtex"].is_file()


@needs_upstream
def test_empty_corpus_and_all_rejected_still_validate(
    lib: Library, papers: dict[str, str], tmp_path: Path
) -> None:
    res = export_passport(
        lib,
        SelectionParams(paper_ids=[papers["D"], papers["E"]]),
        tmp_path / "exports",
        ars_roots=_upstream_roots()[:1],
        validator_python=sys.executable,
    )
    assert read_yaml(res.files["passport"]) == {"literature_corpus": []}
    assert len(read_yaml(res.files["rejection_log"])["rejected"]) == 2
    assert res.manifest["validation"]["status"] == "passed"
    assert any("empty" in w for w in res.manifest["warnings"])


@needs_upstream
def test_upstream_validator_really_rejects_a_bad_passport(tmp_path: Path) -> None:
    """Guards against a vacuous pass: the same runner must fail on an invalid entry."""
    bad = tmp_path / "passport.yaml"
    bad.write_text(
        yaml.safe_dump({"literature_corpus": [{"citation_key": "x1", "title": "No year"}]})
    )
    log = tmp_path / "rejection_log.yaml"
    log.write_text(
        yaml.safe_dump(
            {
                "adapter_name": "a",
                "adapter_version": "1",
                "generated_at": "2026-01-01T00:00:00Z",
                "rejected": [],
            }
        )
    )
    r = run_validator(_upstream_roots()[0], bad, log, python=sys.executable)
    assert r["ok"] is False and r["returncode"] == 1 and "year" in r["stderr"]


# ----------------------------------------------------------------------------- validator gating
def _fake_ars(tmp_path: Path, exit_code: int) -> Path:
    root = tmp_path / f"fake_ars_{exit_code}"
    (root / "scripts").mkdir(parents=True)
    (root / "shared/contracts/passport").mkdir(parents=True)
    for n in ("literature_corpus_entry", "rejection_log"):
        (root / f"shared/contracts/passport/{n}.schema.json").write_text("{}")
    (root / "scripts/check_literature_corpus_schema.py").write_text(
        f"import sys\nprint('boom: invalid', file=sys.stderr)\nraise SystemExit({exit_code})\n"
    )
    return root


def test_validation_failure_is_loud_and_never_published(
    lib: Library, papers: dict[str, str], tmp_path: Path
) -> None:
    out = tmp_path / "exports"
    with pytest.raises(ExportValidationError) as ei:
        export_passport(
            lib,
            SelectionParams(paper_ids=[papers["A"]]),
            out,
            ars_roots=[_fake_ars(tmp_path, 1)],
            validator_python=sys.executable,
        )
    assert "boom: invalid" in ei.value.message
    names = sorted(p.name for p in out.iterdir())
    assert len(names) == 1 and names[0].endswith("-INVALID")  # kept for inspection only
    m = json.loads((ei.value.kept_at / "export_manifest.json").read_text())
    assert m["validation"]["status"] == "failed"


def test_validator_must_be_configured_unless_explicitly_disabled(
    lib: Library, papers: dict[str, str], tmp_path: Path
) -> None:
    with pytest.raises(ExportError) as ei:
        export_passport(lib, SelectionParams(paper_ids=[papers["A"]]), tmp_path / "x")
    assert ei.value.code == "validator_required"
    assert not (tmp_path / "x").exists()


def test_validator_pass_with_fake_upstream_records_result(
    lib: Library, papers: dict[str, str], tmp_path: Path
) -> None:
    res = export_passport(
        lib,
        SelectionParams(paper_ids=[papers["A"]]),
        tmp_path / "exports",
        ars_roots=[_fake_ars(tmp_path, 0)],
        validator_python=sys.executable,
    )
    r = res.manifest["validation"]["results"][0]
    assert r["ok"] and r["upstream"]["commit"] is None  # not a git checkout: reported, not faked
    assert r["argv"][0] == sys.executable and "--passport" in r["argv"]


def test_invalid_ars_root_is_rejected(lib: Library, papers: dict[str, str], tmp_path: Path) -> None:
    with pytest.raises(ExportError) as ei:
        export_passport(
            lib,
            SelectionParams(paper_ids=[papers["A"]]),
            tmp_path / "exports",
            ars_roots=[tmp_path],
        )
    assert ei.value.code == "ars_root_invalid"
    assert not [p for p in (tmp_path / "exports").iterdir() if not p.name.startswith(".")]


# ----------------------------------------------------------------------------- atomicity
def test_exports_never_overwrite_and_leave_no_staging(
    lib: Library, papers: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(passport_mod, "utcnow", lambda: "2026-12-09T10:00:00Z")
    p = SelectionParams(paper_ids=[papers["A"]])
    r1 = _export(lib, tmp_path, p)
    before = {f.name: f.read_bytes() for f in r1.directory.iterdir()}
    r2 = _export(lib, tmp_path, SelectionParams(paper_ids=[papers["B"]]))
    assert r1.directory != r2.directory
    assert r1.directory.name == "20261209T100000Z-explicit_list"
    assert r2.directory.name == "20261209T100000Z-explicit_list-2"
    assert {f.name: f.read_bytes() for f in r1.directory.iterdir()} == before  # untouched
    assert not [p for p in (tmp_path / "exports").iterdir() if p.name.startswith(".staging")]
    assert {f.name for f in r1.directory.iterdir()} == {
        "passport.yaml",
        "rejection_log.yaml",
        "export_manifest.json",
    }  # no leftover temp files
    assert json.loads((r2.directory / "export_manifest.json").read_text())["export_id"] == (
        r2.directory.name
    )


def test_failed_build_leaves_nothing_behind(
    lib: Library, papers: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a: Any, **k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(passport_mod, "write_text_atomic", boom)
    with pytest.raises(OSError, match="disk full"):
        _export(lib, tmp_path, SelectionParams(paper_ids=[papers["A"]]))
    assert list((tmp_path / "exports").iterdir()) == []


def test_atomic_writers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "a.txt"
    write_new_file_atomic(f, "one\n")
    with pytest.raises(FileExistsError):
        write_new_file_atomic(f, "two\n")
    assert f.read_text() == "one\n"
    assert [p.name for p in tmp_path.iterdir()] == ["a.txt"]  # no temp litter

    g = tmp_path / "b.txt"
    g.write_text("old")

    def boom(*a: Any, **k: Any) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        write_text_atomic(g, "new")
    assert g.read_text() == "old"  # the old file is intact
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.txt", "b.txt"]


# ----------------------------------------------------------------------------- modes
def _index(lib: Library, fake_rf: FakeRagflow, pid: str, doc_id: str) -> None:
    ds = lib.ensure_dataset(lib.cfg.ragflow.primary_dataset)
    v = lib.registry.versions_of(pid)[0] if lib.registry.versions_of(pid) else None
    if v is None:
        vid = lib.registry.ensure_pending_version(pid, "test", "v1", None, {})
    else:
        vid = v["version_id"]
    row = lib.registry.ensure_index_document(vid, ds["name"], ds["fingerprint_id"], f"{pid}.pdf")
    lib.registry.update_index_document(row["id"], ragflow_doc_id=doc_id, state="indexed")


def _fake_retrieve(fake_rf: FakeRagflow, order: list[str]) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def retrieve(question: str, dataset_ids: list[str], **kw: Any) -> dict[str, Any]:
        calls.append({"question": question, **kw})
        return {
            "chunks": [
                {"id": f"{d}-c0", "document_id": d, "content": "x", "positions": [[1, 0, 1, 0, 1]]}
                for d in order
            ]
        }

    fake_rf.retrieve = retrieve  # type: ignore[method-assign]
    return calls


def test_question_mode_takes_top_n_papers_and_says_it_is_not_complete(
    lib: Library, fake_rf: FakeRagflow, papers: dict[str, str], tmp_path: Path
) -> None:
    _index(lib, fake_rf, papers["A"], "docA")
    _index(lib, fake_rf, papers["B"], "docB")
    _index(lib, fake_rf, papers["C"], "docC")
    calls = _fake_retrieve(fake_rf, ["docB", "docA", "docC"])
    res = _export(lib, tmp_path, SelectionParams(question="attention", cap=2))
    assert calls  # the retrieval facade was used
    m = res.manifest
    assert m["included_paper_ids"] == sorted([papers["B"], papers["A"]])  # top 2 only
    assert m["selection"]["complete_enumeration"] is False and m["selection"]["mode"] == "question"
    assert (
        m["dataset"]["name"] == lib.cfg.ragflow.primary_dataset and m["dataset"]["fingerprint_id"]
    )
    assert m["query"]["question"] == "attention" and m["query"]["effective_cap"] == 2
    ranks = {c["paper_id"]: c["rank"] for c in m["candidates"]}
    assert ranks == {papers["B"]: 1, papers["A"]: 2}
    assert m["selection"]["retrieval"]["legs"]["dense"]["status"] == "ok"


def test_question_cap_above_retrieval_max_is_reported(
    lib: Library, fake_rf: FakeRagflow, papers: dict[str, str], tmp_path: Path
) -> None:
    _index(lib, fake_rf, papers["A"], "docA")
    _fake_retrieve(fake_rf, ["docA"])
    res = _export(lib, tmp_path, SelectionParams(question="q", cap=500))
    assert res.manifest["query"]["effective_cap"] == 50
    assert any("exceeds" in w for w in res.manifest["warnings"])


def test_question_year_filter_reports_omissions_and_skips_explicit_ids(
    lib: Library, fake_rf: FakeRagflow, papers: dict[str, str], tmp_path: Path
) -> None:
    _index(lib, fake_rf, papers["A"], "docA")
    _index(lib, fake_rf, papers["B"], "docB")
    _fake_retrieve(fake_rf, ["docA", "docB"])
    params = SelectionParams(question="q", paper_ids=[papers["A"]], year_from=2019, cap=5)
    m = _export(lib, tmp_path, params).manifest
    # B (2020) passes; A (2017) fails the filter but was requested explicitly -> still included
    assert m["included_paper_ids"] == sorted([papers["A"], papers["B"]])
    assert m["selection"]["mode"] == "question+explicit_list"
    params = SelectionParams(question="q", year_from=2019, cap=5)
    m = _export(lib, tmp_path, params).manifest
    assert m["included_paper_ids"] == [papers["B"]]
    om = [o for o in m["omitted"] if o["stage"] == "filter"]
    assert om[0]["paper_id"] == papers["A"] and "year_from" in om[0]["detail"]


def test_explicit_list_never_calls_retrieval_and_is_not_truncated(
    lib: Library, fake_rf: FakeRagflow, papers: dict[str, str], tmp_path: Path
) -> None:
    def no_retrieve(*a: Any, **k: Any) -> dict[str, Any]:
        raise AssertionError("explicit-list export must not query RAGFlow")

    fake_rf.retrieve = no_retrieve  # type: ignore[method-assign]
    many = [papers[k] for k in "ABCF"]
    res = _export(lib, tmp_path, SelectionParams(paper_ids=many, cap=1))  # cap ignored
    assert len(res.manifest["included_paper_ids"]) == 4
    assert res.manifest["query"]["effective_cap"] is None


def test_duplicate_aliases_collapse_to_one_paper(
    lib: Library, papers: dict[str, str], tmp_path: Path
) -> None:
    ids = ["arxiv:2402.12345", papers["A"], "https://arxiv.org/abs/2402.12345", "arxiv:2402.12345"]
    res = _export(lib, tmp_path, SelectionParams(paper_ids=ids))
    cand = res.manifest["candidates"]
    assert len(cand) == 1 and len(cand[0]["requested_as"]) == 3


def test_project_enumeration_with_observed_window(
    lib: Library, papers: dict[str, str], tmp_path: Path
) -> None:
    m = _export(lib, tmp_path, SelectionParams(project="proj1")).manifest
    assert m["included_paper_ids"] == sorted([papers["A"], papers["B"]])
    assert m["selection"]["complete_enumeration"] is True
    m = _export(
        lib, tmp_path, SelectionParams(project="proj1", observed_since="2026-04-01")
    ).manifest
    assert m["included_paper_ids"] == [papers["B"]]
    assert [o["stage"] for o in m["omitted"]] == ["filter"]


def test_selection_requires_something(lib: Library) -> None:
    with pytest.raises(ExportError):
        select_candidates(lib, SelectionParams())
    with pytest.raises(ExportError):
        select_candidates(lib, SelectionParams(paper_ids=["x"], observed_since="yesterday"))


# ----------------------------------------------------------------------------- BibTeX
def _brace_balanced(s: str) -> bool:
    depth = 0
    for ch in s:
        depth += (ch == "{") - (ch == "}")
        if depth < 0:
            return False
    return depth == 0


def test_bibtex_escaping_and_capitalisation() -> None:
    assert escape_text("a & b % c $d$ #e f_g ~h ^i") == (
        r"a \& b \% c \$d\$ \#e f\_g \textasciitilde{}h \textasciicircum{}i"
    )
    assert (
        escape_text("back\\slash {x}")
        == r"back\textbackslash{}slash \textbraceleft{}x\textbraceright{}"
    )
    t = protect_title("Deep Learning & BERT: 50% Gains for iPhone")
    assert t == r"Deep {Learning} \& {BERT:} 50\% {Gains} for {iPhone}"
    assert protect_title("Attention Is All You Need") == "Attention {Is All You Need}"
    assert _brace_balanced(protect_title("Unbalanced } { braces \\ in title"))
    assert format_author({"family": "LeCun", "given": "Yann"}) == "LeCun, Yann"
    assert format_author({"literal": "World Health Organization"}) == "{World Health Organization}"
    assert (
        format_author({"family": "King", "given": "M. L.", "suffix": "Jr."}) == "King, Jr., M. L."
    )


def test_bibtex_entry_types() -> None:
    assert entry_type(None, True) == "misc" and entry_type("arXiv.org", True) == "misc"
    assert entry_type("Proceedings of NeurIPS", False) == "inproceedings"
    assert entry_type("Nature Machine Intelligence", False) == "article"
    assert entry_type(None, False) == "misc"
    assert entry_type("Journal of ML Research", True) == "article"  # published venue wins


def test_bibtex_from_registry_only_with_passport_keys(
    lib: Library, papers: dict[str, str], tmp_path: Path
) -> None:
    sel = select_candidates(lib, SelectionParams(paper_ids=[papers[k] for k in "ABCDEF"]))
    keys = assign_citation_keys(lib)
    text, skipped = render_bibtex(lib, sel, keys)
    assert {s["paper_id"] for s in skipped} == {papers["D"], papers["E"]}
    entries = re.findall(r"^@(\w+)\{([^,]+),", text, flags=re.M)
    assert sorted(k for _, k in entries) == sorted(keys[papers[k]] for k in "ABCF")
    assert _brace_balanced(text)
    assert "@misc{vaswani2017attention," in text
    assert "eprint = {2402.12345}" in text and "archivePrefix = {arXiv}" in text
    b = text[text.index("@inproceedings") :].split("\n}\n")[0]
    assert "booktitle = {Proceedings of NeurIPS}" in b and "doi = {10.1234/abc_def}" in b
    assert r"\& {BERT:}" in b and r"50\%" in b and r"\$x\_1\$" in b
    assert "{World Health Organization}" in b and "van der Berg, Jan" in b
    f = text[text.index("@article") :].split("\n}\n")[0]
    assert "journal = {Nature Machine Intelligence}" in f
    assert "du Châtelet" in f or "Châtelet, Émilie" in f
    # nothing invented: no abstract/url/pages/volume fields, no empty fields
    assert not re.search(r"^\s*(abstract|url|pages|volume|publisher|note)\s*=", text, flags=re.M)


def test_bibtex_entry_has_no_empty_or_invented_fields(lib: Library, papers: dict[str, str]) -> None:
    paper = lib.registry.get_paper(papers["C"]) or {}
    basis = evaluate(paper["title"], paper["authors"], paper["year"])
    entry = bibtex_entry(paper, basis, "vaswani2017attentiona")
    assert entry.startswith("@misc{vaswani2017attentiona,\n")
    assert re.findall(r"^  (\w+) =", entry, flags=re.M) == [
        "author", "title", "year", "eprint", "archivePrefix",
    ]  # fmt: skip


# ----------------------------------------------------------------------------- CLI
def _cli(lib: Library, monkeypatch: pytest.MonkeyPatch, args: list[str]) -> Any:
    monkeypatch.setattr(export_cli, "load_config", lambda path=None: lib.cfg)
    monkeypatch.setattr(export_cli, "Library", lambda cfg: lib)
    return CliRunner().invoke(export_cli.app, args)


def test_cli_passport_and_bibtex(
    lib: Library, papers: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "exp"
    ars = _fake_ars(tmp_path, 0)
    r = _cli(
        lib,
        monkeypatch,
        [
            "passport", "--paper", papers["A"], "--paper", papers["D"], "--out", str(out),
            "--ars-root", str(ars), "--validator-python", sys.executable, "--bibtex", "--json",
        ],
    )  # fmt: skip
    assert r.exit_code == 0, r.output
    s = json.loads(r.stdout.strip().splitlines()[-1])
    assert s["included"] == 1 and s["omitted"] == 1 and s["validation"] == "passed"
    assert Path(s["files"]["bibtex"]).is_file()

    bib = tmp_path / "refs.bib"
    r = _cli(lib, monkeypatch, ["bibtex", "--paper", papers["A"], "--out", str(bib)])
    assert r.exit_code == 0 and "@misc{vaswani2017attention," in bib.read_text()
    r = _cli(lib, monkeypatch, ["bibtex", "--paper", papers["A"], "--out", str(bib)])
    assert r.exit_code == 1 and "refusing to overwrite" in r.output  # never overwrites

    r = _cli(lib, monkeypatch, ["passport", "--out", str(out), "--no-validate"])
    assert r.exit_code == 1 and "invalid_selection" in r.output

    r = _cli(lib, monkeypatch, ["passport", "--paper", papers["A"], "--out", str(out)])
    assert r.exit_code == 1 and "validator_required" in r.output


def test_the_export_commands_use_the_config_of_the_main_command(
    lib: Library, papers: dict[str, str], tmp_path: Path
) -> None:
    config = tmp_path / "library.yaml"
    config.write_text(
        yaml.safe_dump({"library": lib.cfg.library.model_dump(mode="json")}), encoding="utf-8"
    )
    bib = tmp_path / "refs.bib"
    args = ["--config", str(config), "export", "bibtex", "--paper", papers["A"], "--out", str(bib)]
    r = CliRunner().invoke(cli.app, args)
    assert r.exit_code == 0, r.output
    assert "@misc{vaswani2017attention," in bib.read_text()
    missing = [args[0], str(tmp_path / "absent.yaml"), *args[2:]]
    assert CliRunner().invoke(cli.app, missing).exit_code != 0


def test_the_commands_print_what_the_selection_warns_about(
    lib: Library, papers: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib.registry.mark_withdrawn("arxiv", "2402.12345", "retracted: fabricated results")
    for args in (["bibtex", "--out", str(tmp_path / "refs.bib")], ["pdfs", str(tmp_path / "pdfs")]):
        r = _cli(lib, monkeypatch, [*args, "--paper", papers["A"]])
        assert r.exit_code == 0, r.output
        assert "fabricated results" in r.stderr
