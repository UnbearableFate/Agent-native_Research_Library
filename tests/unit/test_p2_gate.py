"""Link a prior observation when a matching survey item arrives."""

from __future__ import annotations

from agent_native_research_library import service
from agent_native_research_library.library import Library
from tests.conftest import submit_pdf

# ---- provenance: every gateway request leaves an attributable receipt -------------------------


def test_observations_recorded_before_the_paper_existed_are_linked_afterwards(lib: Library) -> None:
    # an agent reported using the paper (version-suffixed form) before anything fetched it
    service.record_access(
        lib, event_id="e1", identifier="arxiv:2402.12345v1", action="cited", agent="codex"
    )
    r = submit_pdf(lib, "arxiv:2402.12345", agent="claude-code")
    from agent_native_research_library.worker import Worker

    Worker(lib).run_until([r["job_id"]], 30, poll_s=0.01)
    seen = {
        (o["agent"], o["action"])
        for o in service.get_paper(lib, "arxiv:2402.12345")["observations"]
    }
    assert ("codex", "cited") in seen and ("claude-code", "fetched") in seen
