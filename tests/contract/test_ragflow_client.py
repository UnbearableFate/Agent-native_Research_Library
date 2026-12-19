"""Contract tests: RagflowClient against recorded v1.1.0 envelope/status behaviours (mocked)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx

from agent_native_research_library.ragflow import RagflowClient, RagflowError

BASE = "http://rf.test"


@pytest.fixture
def rf() -> RagflowClient:
    return RagflowClient(BASE, "ragflow-test-key-0123456789abcdef", timeout=5)


@respx.mock
def test_business_error_with_http_200_is_an_error(rf: RagflowClient) -> None:
    respx.get(f"{BASE}/api/v1/datasets").mock(
        return_value=httpx.Response(200, json={"code": 102, "message": "nope"})
    )
    with pytest.raises(RagflowError) as ei:
        rf.find_dataset("x")
    assert ei.value.code == 102 and not ei.value.retryable


@respx.mock
def test_5xx_and_429_and_transport_errors_are_retryable(rf: RagflowClient) -> None:
    route = respx.get(f"{BASE}/api/v1/datasets")
    for resp in (httpx.Response(503), httpx.Response(429), httpx.ConnectError("x")):
        route.mock(side_effect=[resp])
        with pytest.raises(RagflowError) as ei:
            rf.find_dataset("x")
        assert ei.value.retryable


@respx.mock
def test_non_json_body_is_an_error(rf: RagflowClient) -> None:
    respx.get(f"{BASE}/api/v1/datasets").mock(return_value=httpx.Response(200, text="<html>"))
    with pytest.raises(RagflowError):
        rf.find_dataset("x")


@respx.mock
def test_find_dataset_requires_exact_name(rf: RagflowClient) -> None:
    respx.get(f"{BASE}/api/v1/datasets").mock(
        return_value=httpx.Response(
            200,
            json={"code": 0, "data": [{"id": "1", "name": "lib(1)"}, {"id": "2", "name": "lib"}]},
        )
    )
    assert rf.find_dataset("lib")["id"] == "2"
    assert rf.find_dataset("other") is None


@respx.mock
def test_create_dataset_refuses_auto_suffixed_name(rf: RagflowClient) -> None:
    respx.post(f"{BASE}/api/v1/datasets").mock(
        return_value=httpx.Response(200, json={"code": 0, "data": {"id": "9", "name": "lib(1)"}})
    )
    deleted = respx.delete(f"{BASE}/api/v1/datasets").mock(
        return_value=httpx.Response(200, json={"code": 0})
    )
    with pytest.raises(RagflowError, match="collision"):
        rf.create_dataset("lib", "m@i@p")
    assert deleted.called  # the stray dataset is removed, never adopted


@respx.mock
def test_find_document_name_miss_is_none_not_error(rf: RagflowClient) -> None:
    respx.get(f"{BASE}/api/v1/datasets/d/documents").mock(
        return_value=httpx.Response(
            200, json={"code": 102, "message": "you don't own the document v-x.pdf"}
        )
    )
    assert rf.find_document_by_name("d", "v-x.pdf") is None


@respx.mock
def test_upload_detects_server_side_rename_as_duplicate(rf: RagflowClient, tmp_path: Path) -> None:
    f = tmp_path / "a.pdf"
    f.write_bytes(b"%PDF-1.4\n")
    respx.post(f"{BASE}/api/v1/datasets/d/documents").mock(
        return_value=httpx.Response(
            200,
            json={
                "code": 0,
                "data": [{"id": "x", "name": "v-1(1).pdf", "ingestion_status": "UNSTART"}],
            },
        )
    )
    with pytest.raises(RagflowError, match="unexpected upload result"), f.open("rb") as pdf:
        rf.upload_document("d", pdf, "v-1.pdf")


@respx.mock
def test_retrieval_payload_and_envelope(rf: RagflowClient) -> None:
    route = respx.post(f"{BASE}/api/v1/retrieval").mock(
        return_value=httpx.Response(
            200, json={"code": 0, "data": {"chunks": [{"id": "c"}], "total": 1}}
        )
    )
    data = rf.retrieve(
        "q", ["d"], page_size=5, keywords_similarity_weight=0.0, document_ids=["doc"]
    )
    assert data["chunks"] == [{"id": "c"}]
    body = httpx.Request("POST", BASE, content=route.calls[0].request.content).read()
    import json

    sent = json.loads(body)
    assert sent["keywords_similarity_weight"] == 0.0 and sent["document_ids"] == ["doc"]
    assert sent["dataset_ids"] == ["d"] and "Authorization" in route.calls[0].request.headers


@respx.mock
def test_api_key_never_appears_in_error_text(rf: RagflowClient) -> None:
    respx.get(f"{BASE}/api/v1/datasets").mock(
        return_value=httpx.Response(
            200, json={"code": 109, "message": "bad key ragflow-test-key-0123456789abcdef"}
        )
    )
    with pytest.raises(RagflowError) as ei:
        rf.find_dataset("x")
    assert "ragflow-test-key" not in str(ei.value)
