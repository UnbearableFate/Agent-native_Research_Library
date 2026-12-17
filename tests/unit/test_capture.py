from __future__ import annotations

import hashlib

from typer.testing import CliRunner

from agent_native_research_library import capture
from agent_native_research_library.library import Library

runner = CliRunner()


def test_reconcile_records_citations_without_upgrading_read_scope(lib: Library) -> None:
    text = (
        "References\n[1] Gupta et al. Shampoo. arXiv:1802.09568\n"
        "[2] https://doi.org/10.1145/3292500.3330701\n[3] https://arxiv.org/abs/1802.09568v2\n"
    )
    r1 = capture.reconcile_report(lib, text, agent="codex", task_id="t1")
    base = hashlib.blake2b(b"codex|t1", digest_size=12).hexdigest()
    with lib.registry.write() as c:
        c.execute("UPDATE observations SET event_id=? || identifier", (f"reconcile:{base}:",))
    r2 = capture.reconcile_report(lib, text, agent="codex", task_id="t1")
    assert r1["identifiers"] == 2 and r1["newly_recorded"] == 2
    assert r2["newly_recorded"] == 0  # replaying the same report is idempotent
    for expected in (2, 0):
        result = capture.reconcile_report(lib, text, agent="codex", task_id="t1", project="other")
        assert result["newly_recorded"] == expected
    with lib.registry.read() as c:
        scopes = {tuple(r) for r in c.execute("SELECT action, read_scope FROM observations")}
    assert scopes == {("cited", "unknown")}
