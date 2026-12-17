"""Upgrading a library preserves archived data and settles removed download tasks."""

import sqlite3
from pathlib import Path

import pytest

from agent_native_research_library import registry
from agent_native_research_library.config import load_config
from agent_native_research_library.errors import LibraryError
from agent_native_research_library.registry import Registry


def test_upgrade_retires_fetch_jobs_and_fences_old_clients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A deployed instance may still have sleeping, queued, and leased fetch jobs.
    previous = tmp_path / "previous" / "migrations"
    previous.mkdir(parents=True)
    for migration in Path(registry.__file__).with_name("migrations").glob("*.sql"):
        if int(migration.name.split("_", 1)[0]) < 12:
            (previous / migration.name).symlink_to(migration)
    path = tmp_path / "library.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(registry.resources, "files", lambda _: previous.parent)
        old = Registry(path)
        ids = {}
        for state in ("queued", "leased", "retry_wait", "succeeded", "permanent_failure"):
            job, _ = old.enqueue_job("fetch", state, {})
            ids[state] = job["job_id"]
            with old.write() as conn:
                conn.execute("UPDATE jobs SET state=? WHERE job_id=?", (state, job["job_id"]))
        index, _ = old.enqueue_job("index", "index:existing", {"version_id": "old-pdf"})

    upgraded = Registry(path)
    for state in ("queued", "leased", "retry_wait"):
        receipt = upgraded.get_job(ids[state])
        assert receipt is not None
        assert (receipt["state"], receipt["error_code"]) == ("permanent_failure", "fetch_retired")
    for state in ("succeeded", "permanent_failure"):
        receipt = upgraded.get_job(ids[state])
        assert receipt is not None and receipt["state"] == state and receipt["error_code"] is None

    pending = upgraded.get_job(index["job_id"])
    assert pending is not None and pending["state"] == "queued"
    with pytest.raises(LibraryError) as exc:
        old.enqueue_job("index", "stale-writer", {})
    assert exc.value.code == "schema_mismatch"
    # The database triggers still protect against older binaries without the schema guard.
    with pytest.raises(sqlite3.IntegrityError, match="fetch_retired"):
        upgraded.enqueue_job("fetch", "retry-new-id", {})
    with pytest.raises(sqlite3.IntegrityError, match="fetch_retired"):
        upgraded.requeue_job(ids["queued"])


def test_existing_config_rejects_removed_provider_options(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "library:\n  home: /tmp/old-library\n  approved_hosts: [arxiv.org]\n"
        "search:\n  default_sources: [arxiv]\nagents:\n  max_parallel_search: 2\n"
    )
    with pytest.raises(ValueError, match="extra_forbidden"):
        load_config(cfg_file)
