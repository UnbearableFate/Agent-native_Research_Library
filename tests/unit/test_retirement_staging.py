import json

import pytest
import yaml

from agent_native_research_library.config import AgentsConfig
from scripts.check_scout_trace import audit
from scripts.stage_settings import stage


def test_staging(tmp_path):
    base, side, out, other = [tmp_path / n for n in ["base", "side", "out", "other"]]
    base.write_text("agents: {scout: {max_parallel: 3}}")
    side.write_text(
        json.dumps(
            dict(
                library_id="private",
                projects=["secret"],
                cache=False,
                working=True,
                foreground=dict(limits={}),
            )
        )
    )
    other.write_text(
        "acquisition: {version: 2, library_id: private, projects: [other], providers: [], token_budget: 123, workflows: {deep-research: {min_papers: 42}}}"
    )
    for p in [base, side, other]:
        p.chmod(0o600)
    scan = stage(base, other, side)
    assert scan["before"] == scan["after"] and "secret" not in json.dumps(scan)
    with pytest.raises(ValueError):
        stage(base, other, side, out)
    report = stage(base, other, side, out, ("grants",))
    assert report["after"]["grants"] == ["working"] and report["ignored"] == ["foreground"]
    assert "research" not in yaml.safe_load(out.read_bytes())
    assert "foreground" not in out.read_text() and out.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        stage(base, other, side, out, ("research",))
    base.write_text("library: {contact: private}")
    assert stage(base) == {"blocked_paths": ["library.contact"]}
    base.write_text("x: x\nx: y")
    with pytest.raises(ValueError):
        stage(base)


def test_shared_trace():
    config = AgentsConfig.model_validate(
        {"scout": {"max_parallel": 2}, "review": {"allow_scout": True}}
    )

    def trace(*entries):
        return audit(
            [dict(at="2026-01-01T00:00:00Z", caller=c, id=k, action=a) for c, k, a in entries],
            "deep-research",
            5,
            config,
        )

    events = [("main", "m", "launch"), ("main", "m", "timeout"), ("reviewer", "r", "launch")]
    assert trace(*events)["shared_peak"] == 2
    with pytest.raises(ValueError):
        trace(*events, ("reviewer", "s", "launch"))
