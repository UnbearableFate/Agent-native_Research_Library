"""Embedding runtime drift: golden probes, library refusal, doctor reporting."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from agent_native_research_library import service
from agent_native_research_library.embedding.model import (
    GOLDEN_INPUTS,
    EncodeResult,
    Role,
    golden_check,
    golden_record,
)
from agent_native_research_library.library import Library, LibraryError
from tests.conftest import PINNED


class FakeEncoder:
    """Deterministic stand-in: a vector is a fixed function of (role, text) plus a skew."""

    def __init__(self, skew: float = 0.0, fp_id: str = "fp-1") -> None:
        self.skew, self._fp_id = skew, fp_id

    def fingerprint(self) -> dict[str, Any]:
        return {"model_id": "m", "revision": "r", "dtype": "bfloat16"}

    def fingerprint_id(self) -> str:
        return self._fp_id

    def encode(self, texts: list[str], role: Role) -> EncodeResult:
        rows = []
        for t in texts:
            rng = np.random.default_rng(len(t) + (1000 if role is Role.QUERY_PASSAGE else 0))
            v = rng.normal(size=1024).astype(np.float32)
            if self.skew:
                v = v + self.skew * np.random.default_rng(7).normal(size=1024).astype(np.float32)
            rows.append(v / np.linalg.norm(v))
        return EncodeResult(vectors=np.stack(rows), token_counts=[1] * len(texts), role=role)


def test_golden_is_written_once_then_verified(tmp_path: Path) -> None:
    path = tmp_path / "g" / "golden.json"
    assert golden_check(FakeEncoder(), path, write_if_missing=False)["status"] == "unverified"
    first = golden_check(FakeEncoder(), path, write_if_missing=True)
    assert first["status"] == "ok" and first["written"] is True
    again = golden_check(FakeEncoder(), path, write_if_missing=True)
    assert again["status"] == "ok" and again["min_cosine"] >= 0.999 and "written" not in again
    assert len(json.loads(path.read_text())["inputs"]) == len(GOLDEN_INPUTS)


def test_a_changed_runtime_is_reported_as_drift(tmp_path: Path) -> None:
    path = tmp_path / "golden.json"
    path.write_text(json.dumps(golden_record(FakeEncoder())))
    drifted = golden_check(FakeEncoder(skew=0.5), path, write_if_missing=True)
    assert drifted["status"] == "drift" and drifted["min_cosine"] < 0.999


def test_golden_of_another_fingerprint_is_not_compared(tmp_path: Path) -> None:
    path = tmp_path / "golden.json"
    path.write_text(json.dumps(golden_record(FakeEncoder(fp_id="old"))))
    out = golden_check(FakeEncoder(fp_id="new"), path, write_if_missing=True)
    assert out["status"] == "mismatch_config"  # never overwritten, never silently "ok"


def test_library_refuses_to_use_a_drifted_embedding_runtime(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        Library,
        "embedding_health",
        lambda self, **kw: {
            "status": "drift",
            "fingerprint": dict(PINNED),
            "golden": {"status": "drift", "min_cosine": 0.91},
        },
    )
    with pytest.raises(LibraryError) as e:
        lib.current_fingerprint()
    assert e.value.code == "embedding_drift" and "0.91" in e.value.message


@pytest.mark.parametrize(
    ("golden", "expected"),
    [
        ({"status": "ok", "min_cosine": 1.0}, "ok"),
        ({"status": "unverified"}, "warn"),
        ({"status": "drift", "min_cosine": 0.5}, "fail"),
    ],
)
def test_doctor_reports_runtime_golden_status(
    lib: Library, monkeypatch: pytest.MonkeyPatch, golden: dict[str, Any], expected: str
) -> None:
    status = "drift" if golden["status"] == "drift" else "ok"
    monkeypatch.setattr(
        Library,
        "embedding_health",
        lambda self, **kw: {
            "status": status,
            "fingerprint": dict(PINNED),
            "golden": golden,
            "runtime": {"torch": "2.15.0", "transformers": "5.27.0", "source_digest": "abc"},
        },
    )
    checks = {c["check"]: c for c in service.doctor(lib)["checks"]}
    assert checks["embedding_runtime"]["level"] == expected
    assert "torch=2.15.0" in checks["embedding_runtime"]["detail"]
