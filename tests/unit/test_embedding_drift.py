"""Embedding runtime drift: golden probes, library refusal, doctor reporting."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from agent_native_research_library import service
from agent_native_research_library.embedding.model import (
    GOLDEN_INPUTS,
    EncoderConfig,
    EncodeResult,
    Role,
    golden_check,
    golden_record,
)
from agent_native_research_library.embedding.server import create_app
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowClient
from tests.conftest import PINNED

ENCODE, CHECK_KEY = Library.encode, Library.check_embedding_key  # the fixtures replace them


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


def test_non_finite_vectors_are_never_recorded_served_or_accepted(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = FakeEncoder(skew=float("nan"))
    path = tmp_path / "golden.json"
    with pytest.raises(RuntimeError, match="non-finite"):
        golden_check(broken, path, write_if_missing=True)
    assert not path.exists()
    golden_check(FakeEncoder(), path, write_if_missing=True)
    found = golden_check(broken, path, write_if_missing=False)
    assert found["status"] == "drift" and found["min_cosine"] == -1.0  # and valid JSON

    broken.loaded, broken.config = True, EncoderConfig(device="cpu")
    with TestClient(create_app(broken)) as client:  # type: ignore[arg-type]
        for url, body in (
            ("/v1/embeddings", {"input": ["x"]}),
            ("/internal/encode", {"role": "document", "texts": ["x"]}),
        ):
            answer = client.post(url, json=body)
            assert answer.status_code == 500 and "non-finite" in answer.text

    # a service that still answers with null, as an older build does
    monkeypatch.setattr(Library, "pinned_runtime", lambda self: {"fingerprint_id": "fp"})
    monkeypatch.setattr(
        "agent_native_research_library.library.httpx.post",
        lambda url, **kw: httpx.Response(
            200,
            json={"vectors": [[None, 1.0]], "fingerprint_id": "fp"},
            request=httpx.Request("POST", url),
        ),
    )
    with pytest.raises(LibraryError) as e:
        ENCODE(lib, ["x"], Role.DOCUMENT)
    assert e.value.code == "embedding_drift"


@pytest.fixture
def service_at(lib: Library, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The embedding service answers ``status``; requests that a proxy would see are refused."""

    def answer(status: int) -> None:
        def reply(*a: Any, trust_env: bool = True, **k: Any) -> httpx.Response:
            assert not trust_env
            return httpx.Response(status, json={}, request=httpx.Request("POST", "http://x"))

        monkeypatch.setattr(httpx, "get", reply)
        monkeypatch.setattr(httpx, "post", reply)
        monkeypatch.setattr(Library, "pinned_runtime", lambda self, **kw: dict(PINNED))

    return answer


def test_a_refused_key_is_not_an_outage(lib: Library, service_at: Any) -> None:
    for status, code in ((401, "missing_secret"), (503, "embedding_unavailable")):
        service_at(status)
        with pytest.raises(LibraryError) as e:
            ENCODE(lib, ["text"], Role.QUERY_PASSAGE)
        assert e.value.code == code
        assert (lib.cfg.embedding.api_key_env in str(e.value)) == (status == 401)


@pytest.mark.parametrize(
    "needed, given, level",
    [("", "", "ok"), ("one", "", "fail"), ("one", "another", "fail"), ("one", "one", "ok")],
)
def test_doctor_asks_the_embedding_service_about_the_key(
    lib: Library, monkeypatch: pytest.MonkeyPatch, needed: str, given: str, level: str
) -> None:
    env = lib.cfg.embedding.api_key_env
    monkeypatch.setenv(env, given)
    monkeypatch.setenv(lib.cfg.ragflow.api_key_env, "key")
    monkeypatch.setattr(Library, "check_embedding_key", CHECK_KEY)
    client = TestClient(create_app(FakeEncoder(), api_key=needed))  # type: ignore[arg-type]
    monkeypatch.setattr(httpx, "get", lambda url, headers, **_: client.get(url, headers=headers))
    report = service.doctor(lib)
    assert {c["check"]: c["level"] for c in report["checks"]}[f"secret:{env}"] == level
    assert (report["status"] == "fail") == (level == "fail")


def test_no_loopback_client_follows_the_proxy_of_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("http_proxy", "http://proxy.invalid:1")
    client = RagflowClient("http://127.0.0.1:1", "key")
    assert not client._client.trust_env
