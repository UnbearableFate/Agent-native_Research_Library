from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from agent_native_research_library.export.model import (
    ExportError,
    SelectionParams,
    select_candidates,
)
from agent_native_research_library.export.pdfs import INDEX_JSON, MARKER, export_pdfs, readable_name
from agent_native_research_library.library import Library
from agent_native_research_library.schemas import Namespace
from agent_native_research_library.storage import hash_file
from tests.unit.test_export import add_paper


@pytest.fixture
def two(lib: Library) -> dict[str, str]:
    a = add_paper(
        lib,
        (Namespace.ARXIV, "1706.03762"),
        title="Attention Is All You Need",
        authors=["Ashish Vaswani", "Noam Shazeer"],
        year=2017,
        pdf=True,
    )
    b = add_paper(
        lib,
        (Namespace.ARXIV, "2402.00001"),
        title="Réseaux de neurones: étude | partie",
        authors=["Élodie du Châtelet"],
        year=2024,
        pdf=True,
    )
    c = add_paper(lib, (Namespace.ARXIV, "2402.00002"), title="No pdf", authors=["X Y"], year=2024)
    return {"a": a, "b": b, "c": c}


def _sel(lib: Library, ids: list[str]):  # type: ignore[no-untyped-def]
    return select_candidates(lib, SelectionParams(paper_ids=ids))


def test_export_copies_verified_read_only_files_with_readable_names(
    lib: Library, two: dict[str, str], tmp_path: Path
) -> None:
    dest = tmp_path / "mac"
    r = export_pdfs(lib, _sel(lib, list(two.values())), dest)
    assert (
        r["papers"] == 2
        and r["copied"] == 2
        and [s["paper_id"] for s in r["skipped"]] == [two["c"]]
    )
    idx = json.loads((dest / INDEX_JSON).read_text())["papers"]
    names = sorted(e["file"] for e in idx)
    assert names[0].startswith("Chatelet-2024-Reseaux-de-neurones-etude-partie--")
    assert names[1].startswith("Vaswani-2017-Attention-Is-All-You-Need--")
    for e in idx:
        f = dest / e["file"]
        assert hash_file(f) == e["digest"]  # copy verified against the archive digest
        assert not (f.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        assert "/" not in e["file"] and all(ord(ch) < 128 for ch in e["file"])
    md = (dest / "INDEX.md").read_text()
    assert (dest / MARKER).is_file() and "étude / partie" in md  # a pipe cannot break the table
    assert sum(1 for ln in md.splitlines() if ln.startswith("| ") and ".pdf" in ln) == 2


def test_second_run_is_incremental_and_prune_only_removes_its_own_files(
    lib: Library, two: dict[str, str], tmp_path: Path
) -> None:
    dest = tmp_path / "mac"
    export_pdfs(lib, _sel(lib, [two["a"], two["b"]]), dest)
    again = export_pdfs(lib, _sel(lib, [two["a"], two["b"]]), dest)
    assert again["copied"] == 0 and again["unchanged"] == 2
    stray = dest / "mine.txt"
    stray.write_text("not created by the export")
    r = export_pdfs(lib, _sel(lib, [two["a"]]), dest, prune=True)
    assert len(r["pruned"]) == 1 and stray.exists()
    assert len([p for p in dest.glob("*.pdf")]) == 1
    # without --prune nothing is removed
    export_pdfs(lib, _sel(lib, [two["a"], two["b"]]), dest)
    export_pdfs(lib, _sel(lib, [two["a"]]), dest)
    assert len(list(dest.glob("*.pdf"))) == 2
    assert stray.exists()


def test_refuses_a_directory_it_did_not_create(
    lib: Library, two: dict[str, str], tmp_path: Path
) -> None:
    d = tmp_path / "docs"
    d.mkdir()
    (d / "thesis.pdf").write_bytes(b"precious")
    with pytest.raises(ExportError) as e:
        export_pdfs(lib, _sel(lib, [two["a"]]), d)
    assert (
        e.value.code == "destination_not_empty" and (d / "thesis.pdf").read_bytes() == b"precious"
    )
    f = tmp_path / "afile"
    f.write_text("x")
    with pytest.raises(ExportError):
        export_pdfs(lib, _sel(lib, [two["a"]]), f)


def test_a_corrupted_archive_file_is_never_published_and_does_not_abort_the_rest(
    lib: Library, two: dict[str, str], tmp_path: Path
) -> None:
    sel = _sel(lib, [two["a"], two["b"]])
    bad = next(c for c in sel.candidates if c.paper_id == two["a"])
    p = lib.archive.pdf_path(bad.paper["versions"][0]["digest"])
    os.chmod(p, 0o644)
    p.write_bytes(b"%PDF-1.4 tampered")
    dest = tmp_path / "mac"
    r = export_pdfs(lib, sel, dest)
    assert r["papers"] == 1 and r["copied"] == 1
    assert [s["paper_id"] for s in r["skipped"]] == [two["a"]]
    assert "did not verify" in r["skipped"][0]["reason"]
    assert len(list(dest.glob("*.pdf"))) == 1 and not list(dest.glob(".pdf.*"))
    # and a vanished file is skipped the same way
    p2 = lib.archive.pdf_path(
        next(c for c in sel.candidates if c.paper_id == two["b"]).paper["versions"][0]["digest"]
    )
    os.chmod(p2, 0o644)
    p2.unlink()
    r2 = export_pdfs(lib, sel, tmp_path / "mac2")
    assert r2["papers"] == 0 and len(r2["skipped"]) == 2


def test_prune_removes_files_an_earlier_non_prune_run_left_behind(
    lib: Library, two: dict[str, str], tmp_path: Path
) -> None:
    dest = tmp_path / "mac"
    export_pdfs(lib, _sel(lib, [two["a"], two["b"]]), dest)
    export_pdfs(lib, _sel(lib, [two["a"]]), dest)  # b stays on disk, and stays *listed*
    idx = json.loads((dest / INDEX_JSON).read_text())["papers"]
    assert sorted(bool(e.get("retained")) for e in idx) == [False, True]
    r = export_pdfs(lib, _sel(lib, [two["a"]]), dest, prune=True)
    assert len(r["pruned"]) == 1 and len(list(dest.glob("*.pdf"))) == 1
    assert [e["paper_id"] for e in json.loads((dest / INDEX_JSON).read_text())["papers"]] == [
        two["a"]
    ]


def test_readable_names_are_ascii_bounded_and_unique_per_paper() -> None:
    v = {"version_label": "v2"}
    long = {"paper_id": "a" * 32, "title": "word " * 80, "authors": ["Zoë Ünal"], "year": None}
    n = readable_name(long, v)
    assert n.endswith("--aaaaaaaa-v2.pdf") and len(n) < 150 and n.isascii() and "n.d." in n
    other = {**long, "paper_id": "b" * 32}
    assert readable_name(other, v) != n
    odd = readable_name({"paper_id": "c" * 32, "title": None, "authors": [], "year": 2000}, {})
    assert odd.startswith("Unknown-2000-untitled--")


def test_newest_published_version_is_exported_even_if_an_older_one_was_archived_later(
    lib: Library, two: dict[str, str], tmp_path: Path
) -> None:
    pid = two["a"]
    src = lib.tmp_dir() / "old.part"
    src.write_bytes(b"%PDF-1.4 an older revision, archived later")
    digest = hash_file(src)
    path, _ = lib.archive.adopt(src, digest)
    vid = lib.registry.ensure_pending_version(pid, "arxiv", "v0", None, {})
    lib.registry.attach_artifact(
        vid, digest=digest, path=str(path), size=path.stat().st_size, final_url="",
        retrieved_at="2026-12-31T00:00:00Z", warnings=[], license_=None,
    )  # fmt: skip
    with lib.registry.write() as c:  # make the old label look like the newest archive
        c.execute(
            "UPDATE versions SET created_at='2099-01-01T00:00:00Z' WHERE version_id=?", (vid,)
        )
    ver = select_candidates(lib, SelectionParams(paper_ids=[pid])).candidates[0].paper["versions"]
    assert len(ver) == 2
    r = export_pdfs(lib, _sel(lib, [pid]), tmp_path / "mac")
    idx = json.loads((tmp_path / "mac" / INDEX_JSON).read_text())["papers"]
    assert r["papers"] == 1 and idx[0]["version"] == "v1"  # v1 beats v0 regardless of archive time
    assert not ((tmp_path / "mac" / INDEX_JSON).stat().st_mode & stat.S_IWUSR)


def test_prune_never_deletes_outside_the_export_even_with_a_tampered_index(
    lib: Library, two: dict[str, str], tmp_path: Path
) -> None:
    dest = tmp_path / "mac"
    victim = tmp_path / "victim.pdf"
    victim.write_bytes(b"not ours")
    sub = dest / "sub"
    export_pdfs(lib, _sel(lib, [two["a"]]), dest)
    sub.mkdir()
    (sub / "inner.pdf").write_bytes(b"in a subdirectory")
    idx = json.loads((dest / INDEX_JSON).read_text())
    for name in ("../victim.pdf", "sub/inner.pdf"):
        idx["papers"].append({"file": name, "paper_id": "x", "digest": "d"})
    os.chmod(dest / INDEX_JSON, 0o644)
    (dest / INDEX_JSON).write_text(json.dumps(idx))
    r = export_pdfs(lib, _sel(lib, [two["a"]]), dest, prune=True)
    assert r["pruned"] == [] and victim.exists() and (sub / "inner.pdf").exists()


def test_the_file_is_found_by_its_digest_even_when_the_recorded_path_is_stale(
    lib: Library, two: dict[str, str], tmp_path: Path
) -> None:
    with lib.registry.write() as c:
        c.execute("UPDATE versions SET path=NULL")  # informational only; the digest is the address
    r = export_pdfs(lib, _sel(lib, [two["a"]]), tmp_path / "mac")
    assert r["copied"] == 1 and not r["skipped"]


def test_a_failed_copy_does_not_prune_the_papers_older_file(
    lib: Library, two: dict[str, str], tmp_path: Path
) -> None:
    dest = tmp_path / "mac"
    export_pdfs(lib, _sel(lib, [two["a"]]), dest)
    (old_name,) = (e["file"] for e in json.loads((dest / INDEX_JSON).read_text())["papers"])
    # the paper's archived file goes bad, and its published name changes (new title metadata)
    with lib.registry.write() as c:
        c.execute("UPDATE papers SET title='A completely different title' WHERE paper_id=?",
                  (two["a"],))  # fmt: skip
    digest = lib.registry.get_paper(two["a"])["versions"][0]["digest"]  # type: ignore[index]
    lib.archive.pdf_path(digest).chmod(0o600)
    lib.archive.pdf_path(digest).write_bytes(b"damaged")
    r = export_pdfs(lib, _sel(lib, [two["a"]]), dest, prune=True)
    assert r["skipped"] and r["pruned"] == []
    assert (dest / old_name).is_file()  # the reader keeps what they had
