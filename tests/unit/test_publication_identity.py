"""A native publication has one identity (its manifest's ``check``, unique per publication through
a random token), and a checkpoint fences every publication it used, also when two versions share
bytes and read different publications (plan 1.1; review round 2, H1)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_native_research_library import audit, dossiers, native_text
from agent_native_research_library.library import Library, LibraryError
from tests import native_fixtures as F
from tests.conftest import FakeRagflow
from tests.unit.test_native_evidence import ARX, cite, page_chunks
from tests.unit.test_native_extraction import ingest, version
from tests.unit.test_novelty import index_version

LABEL = "domain-b.identity"
DAY = "2026-12-01"


@pytest.fixture(scope="module")
def v3_bytes() -> bytes:
    return F.paper_pdf("v3")


def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_text, "utcnow", lambda: "2026-12-14T00:00:00Z")


def test_a_republication_in_the_same_second_has_another_identity(
    lib: Library, v3_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen_clock(monkeypatch)
    v = version(lib, ingest(lib, v3_bytes)["version_id"])
    first = native_text.winner(lib, v["digest"])
    assert first is not None
    pub = native_text.publication(first)
    assert native_text.served(lib, v["digest"], first.generation, pub)
    native_text.revoke(lib, v["digest"])
    assert not native_text.served(lib, v["digest"], first.generation, pub)
    native_text.extract(lib, v)
    again = native_text.winner(lib, v["digest"])
    assert again is not None and again.manifest["created_at"] == first.manifest["created_at"]
    assert native_text.publication(again) != pub
    assert not native_text.served(lib, v["digest"], first.generation, pub)


def test_a_manifest_whose_body_does_not_match_its_check_is_not_served(
    lib: Library, v3_bytes: bytes
) -> None:
    v = version(lib, ingest(lib, v3_bytes)["version_id"])
    text = native_text.winner(lib, v["digest"])
    assert text is not None
    path = text.root / "manifest.json"
    m = json.loads(path.read_text())
    m["seconds"] = 999.0  # the body changed, the stored check did not
    path.chmod(0o600)  # published entries are read-only
    path.write_text(json.dumps(m))
    assert not native_text.served(lib, v["digest"], text.generation, m["check"])


def test_a_same_second_withdrawal_during_the_checkpoint_refuses_the_save(
    lib: Library, fake_rf: FakeRagflow, v3_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen_clock(monkeypatch)
    v = version(lib, ingest(lib, v3_bytes)["version_id"])
    quote = F.PRESENT[3][0]  # the index lost it: only the native text has it
    index_version(lib, fake_rf, v["version_id"], page_chunks(drop=("demon", "strated")))
    real = fake_rf.list_chunks
    fired: list[bool] = []

    def withdrawing(*a: Any, **k: Any) -> Any:
        if not fired:
            fired.append(True)
            native_text.revoke(lib, v["digest"])
            native_text.extract(lib, v)  # same second, same build, same text
        return real(*a, **k)

    monkeypatch.setattr(fake_rf, "list_chunks", withdrawing)
    with pytest.raises(LibraryError) as e:
        dossiers.save_dossier(
            lib, LABEL, "survey", cite(quote, f"{ARX}v3"), cutoff_date=DAY, checkpoint=True
        )
    assert e.value.code == "stale_checkpoint" and "native text" in e.value.message


def two_aliases(lib: Library, data: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
    """arXiv v1 and v3 of one paper archived with the same bytes (two versions, one digest)."""
    a = version(lib, ingest(lib, data, f"{ARX}v3")["version_id"])
    b = version(lib, ingest(lib, data, f"{ARX}v1", extract=False)["version_id"])
    assert a["version_id"] != b["version_id"] and a["digest"] == b["digest"]
    return a, b


def test_every_publication_a_run_used_is_kept(
    lib: Library, fake_rf: FakeRagflow, v3_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    v3, v1 = two_aliases(lib, v3_bytes)
    for v in (v1, v3):
        index_version(lib, fake_rf, v["version_id"], page_chunks(drop=("demon", "strated")))
    quote = F.PRESENT[3][0]
    text = cite(quote, f"{ARX}v1") + cite(quote, f"{ARX}v3")
    real = fake_rf.list_chunks
    fired: list[bool] = []

    def replacing(*a: Any, **k: Any) -> Any:
        if not fired:  # during the first listing: after v1's native read, before v3's
            fired.append(True)
            native_text.revoke(lib, v3["digest"])
            native_text.extract(lib, v3)
        return real(*a, **k)

    monkeypatch.setattr(fake_rf, "list_chunks", replacing)
    out = audit.audit_text(lib, text, checkpoint=True)
    assert [q["state"] for q in out["quotes"]] == ["verified", "verified"]
    pubs = {e["publication"] for e in out["native_observed"]}
    assert len(out["native_observed"]) == 2 and len(pubs) == 2
    fired.clear()
    with pytest.raises(LibraryError) as e:
        dossiers.save_dossier(lib, LABEL, "survey", text, cutoff_date=DAY, checkpoint=True)
    assert e.value.code == "stale_checkpoint"
    with lib.registry.read() as c:
        assert c.execute("SELECT COUNT(*) FROM dossiers").fetchone()[0] == 0
