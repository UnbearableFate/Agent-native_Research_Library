"""P2 gate behaviours that are about *combining* providers (mock transport; live runs are in
reports/P2.md)."""

from __future__ import annotations

import httpx
import respx

from agent_native_research_library import service
from agent_native_research_library.library import Library
from tests.conftest import make_pdf
from tests.unit.test_ingest import ATOM, mock_arxiv


def oa_work(wid: str, title: str, doi: str | None) -> dict:
    return {
        "id": f"https://openalex.org/{wid}",
        "doi": doi,
        "title": title,
        "publication_year": 2024,
        "authorships": [{"author": {"display_name": "Ada Lovelace"}}],
    }


@respx.mock
async def test_same_paper_from_two_providers_collapses_on_a_verified_alias(lib: Library) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    respx.get("https://api.openalex.org/works").mock(
        return_value=httpx.Response(
            200,
            json={
                "meta": {"count": 1},
                # arXiv DOI = a verified alias of arxiv:2402.12345
                "results": [
                    oa_work("W1", "A Test Paper", "https://doi.org/10.48550/arXiv.2402.12345")
                ],
            },
        )
    )
    out = await service.search_online(lib, "a test paper", sources=["arxiv", "openalex"], limit=5)
    assert len(out["results"]) == 1
    assert sorted(out["results"][0]["sources"]) == ["arxiv", "openalex"]


@respx.mock
async def test_similar_titles_without_a_shared_identifier_are_never_merged(lib: Library) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    respx.get("https://api.openalex.org/works").mock(
        return_value=httpx.Response(
            200,
            json={
                "meta": {"count": 1},
                # identical title and author, different DOI: *not* the same record
                "results": [oa_work("W2", "A Test Paper", "https://doi.org/10.1234/other")],
            },
        )
    )
    out = await service.search_online(lib, "a test paper", sources=["arxiv", "openalex"], limit=5)
    assert len(out["results"]) == 2
    assert all(len(r["sources"]) == 1 for r in out["results"])


@respx.mock
async def test_rate_limited_source_gives_partial_results_with_honest_status(lib: Library) -> None:
    respx.get("https://export.arxiv.org/api/query").mock(
        return_value=httpx.Response(200, content=ATOM.format(v="2"))
    )
    respx.get("https://api.semanticscholar.org/graph/v1/paper/search").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "1"})
    )
    out = await service.search_online(
        lib, "a test paper", sources=["arxiv", "semantic_scholar"], limit=5
    )
    st = {s["source"]: s for s in out["sources"]}
    assert st["arxiv"]["status"] == "ok" and out["results"]
    assert st["semantic_scholar"]["status"] == "failed" and st["semantic_scholar"]["retryable"]
    assert "429" in st["semantic_scholar"]["error"]


# ---- provenance: every gateway request leaves an attributable receipt -------------------------
def obs_of(lib: Library, ident: str) -> list[dict]:
    paper = service.get_paper(lib, ident)
    return paper["observations"]


@respx.mock
def test_a_second_agents_deduplicated_fetch_is_recorded_with_its_own_attribution(
    lib: Library,
) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    first = service.fetch_paper(lib, "arxiv:2402.12345", agent="claude-code", project="P")
    second = service.fetch_paper(lib, "arxiv:2402.12345", agent="codex", project="Q")
    assert second["job_id"] == first["job_id"] and second["deduplicated"] is True
    from agent_native_research_library.worker import Worker

    Worker(lib).run_until([first["job_id"]], 30, poll_s=0.01)
    seen = {(o["agent"], o["project"], o["action"]) for o in obs_of(lib, "arxiv:2402.12345")}
    assert ("claude-code", "P", "fetched") in seen
    assert ("codex", "Q", "fetched") in seen  # linked to the paper once the job created it


@respx.mock
def test_the_same_requester_asking_twice_adds_no_duplicate_receipt(lib: Library) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    a = service.fetch_paper(lib, "arxiv:2402.12345", agent="codex", project="Q")
    service.fetch_paper(lib, "arxiv:2402.12345", agent="codex", project="Q")
    service.fetch_paper(lib, "arxiv:2402.12345", agent="codex", project="Q")
    from agent_native_research_library.worker import Worker

    Worker(lib).run_until([a["job_id"]], 30, poll_s=0.01)
    fetched = [o for o in obs_of(lib, "arxiv:2402.12345") if o["action"] == "fetched"]
    assert len(fetched) == 1


@respx.mock
def test_observations_recorded_before_the_paper_existed_are_linked_afterwards(lib: Library) -> None:
    # an agent reported using the paper (version-suffixed form) before anything fetched it
    service.record_access(
        lib, event_id="e1", identifier="arxiv:2402.12345v1", action="cited", agent="codex"
    )
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    r = service.fetch_paper(lib, "arxiv:2402.12345", agent="claude-code")
    from agent_native_research_library.worker import Worker

    Worker(lib).run_until([r["job_id"]], 30, poll_s=0.01)
    seen = {(o["agent"], o["action"]) for o in obs_of(lib, "arxiv:2402.12345")}
    assert ("codex", "cited") in seen and ("claude-code", "fetched") in seen


@respx.mock
def test_a_hook_captured_event_is_attached_to_the_paper_when_it_is_archived(lib: Library) -> None:
    from agent_native_research_library import capture
    from agent_native_research_library.worker import Worker

    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    ev = {
        "session_id": "s",
        "tool_use_id": "t1",
        "tool_name": "WebFetch",
        "tool_input": {"url": "https://arxiv.org/abs/2402.12345"},
        "tool_response": None,
    }
    out = capture.capture_event(lib, ev, agent="claude-code", project="P")
    assert out["enqueued"] == 1
    Worker(lib).run_until(
        [lib.registry.find_job_by_key("fetch:arxiv:2402.12345@latest")["job_id"]], 30, poll_s=0.01
    )
    actions = {(o["agent"], o["action"]) for o in obs_of(lib, "arxiv:2402.12345")}
    assert ("claude-code", "fetched") in actions
    with lib.registry.read() as c:
        orphans = c.execute(
            "SELECT COUNT(*) FROM observations WHERE paper_id IS NULL AND identifier IS NOT NULL"
        ).fetchone()[0]
    assert orphans == 0


@respx.mock
def test_a_captured_fetch_is_still_observed_when_the_fetch_quota_is_reached(lib: Library) -> None:
    from agent_native_research_library import capture

    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    lib.cfg.library.max_new_fetches_per_hour = 1

    def ev(n: int, url: str) -> dict[str, object]:
        return {"session_id": "s", "tool_use_id": f"t{n}", "tool_name": "WebFetch",
                "tool_input": {"url": url}, "tool_response": None}  # fmt: skip

    a = capture.capture_event(
        lib, ev(1, "https://arxiv.org/abs/2402.12345"), agent="cc", project="P"
    )
    b = capture.capture_event(
        lib, ev(2, "https://arxiv.org/abs/2402.54321"), agent="cc", project="P"
    )
    assert a["enqueued"] == 1 and "not_queued_quota_exceeded" not in a
    assert b["status"] == "captured" and b["enqueued"] == 0 and b["not_queued_quota_exceeded"] == 1
    with lib.registry.read() as c:
        idents = {
            r[0] for r in c.execute("SELECT ident_key FROM observations WHERE action='fetched'")
        }
    assert idents == {"arxiv:2402.12345", "arxiv:2402.54321"}  # the provenance event is not lost
