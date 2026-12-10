from __future__ import annotations

import itertools
import time
from pathlib import Path
from typing import Any

import pytest

from agent_native_research_library.config import Config
from agent_native_research_library.library import Library
from agent_native_research_library.ragflow import RagflowError, RemoteDoc
from agent_native_research_library.search import arxiv as arxiv_mod
from agent_native_research_library.security import UrlPolicy

PINNED = {
    "model_id": "allenai/specter3-base",
    "revision": "6bacee4d34e870d3ea41680d2e176f46d844e5d4",
    "dimension": 1024,
    "pooling": "lasttoken",
    "normalization": "l2",
    "dtype": "bfloat16",
    "max_input_tokens": 4096,
    "instruction_version": "specter3-instr-v1",
    "document_format_version": "specter3-doc-v1",
}


def make_pdf(tag: str = "x", pages: int = 1) -> bytes:
    body = f"%PDF-1.4\n% {tag}\n1 0 obj<</Type/Catalog>>endobj\n" + "%" * 200 + f"\n{tag}\n%%EOF\n"
    return body.encode()


class FakeRagflow:
    """In-memory stand-in for ``RagflowClient`` with controllable failure injection."""

    def __init__(self) -> None:
        self.datasets: dict[str, dict[str, Any]] = {}
        self.docs: dict[str, dict[str, Any]] = {}  # doc_id -> {name, dataset, status, chunks}
        self._ids = itertools.count(1)
        self.upload_calls = 0
        self.parse_calls = 0
        self.fail_next: list[RagflowError] = []
        self.parse_outcome = "COMPLETED"  # COMPLETED | FAILED | EMPTY
        self.polls_until_done = 1
        self.crash_after_upload = False
        self.retrieve_results: list[dict[str, Any]] = []
        self.parser_activity: float | None = None  # epoch seconds of the newest finished document
        self.es_lost = False  # doc store (Elasticsearch) wiped while MySQL metadata survives

    # -- datasets
    def health(self) -> dict[str, Any]:
        return {"db": "ok", "status": "ok"}

    def find_dataset(self, name: str) -> dict[str, Any] | None:
        found = [d for d in self.datasets.values() if d["name"] == name]
        if len(found) > 1:  # like the real client: duplicates are an error, never a guess
            raise RagflowError(f"{len(found)} datasets named {name!r} exist")
        return found[0] if found else None

    def create_dataset(
        self, name: str, ref: str, *, parser_config: Any = None, description: str | None = None
    ) -> dict[str, Any]:
        ds = {
            "id": f"ds{next(self._ids)}",
            "name": name,
            "embedding_model": ref,
            "description": description,
        }
        self.datasets[ds["id"]] = ds
        return ds

    def get_dataset(self, dataset_id: str) -> dict[str, Any]:
        if dataset_id not in self.datasets:
            raise RagflowError(f"dataset {dataset_id} not found", code=102)
        return {**self.datasets[dataset_id], "chunk_count": 0, "document_count": len(self.docs)}

    def update_dataset(self, dataset_id: str, **fields: Any) -> None:
        self.datasets[dataset_id].update(fields)

    # -- documents
    def _maybe_fail(self) -> None:
        if self.fail_next:
            raise self.fail_next.pop(0)

    def find_document_by_name(self, dataset_id: str, name: str) -> RemoteDoc | None:
        self._maybe_fail()
        for did, d in self.docs.items():
            if d["name"] == name and d["dataset"] == dataset_id:
                return self._remote(did)
        return None

    def upload_document(self, dataset_id: str, path: Path, remote_name: str) -> RemoteDoc:
        self._maybe_fail()
        self.upload_calls += 1
        did = f"doc{next(self._ids)}"
        self.docs[did] = {
            "name": remote_name,
            "dataset": dataset_id,
            "status": "UNSTART",
            "polls": 0,
            "chunks": [],
        }
        if self.crash_after_upload:  # ambiguous failure: server stored it, client never heard
            self.crash_after_upload = False
            raise RagflowError("upload: connection reset", retryable=True)
        return self._remote(did)

    def _remote(self, did: str) -> RemoteDoc:
        d = self.docs[did]
        chunks = len(d["chunks"])
        return RemoteDoc(
            id=did,
            name=d["name"],
            ingestion_status=d["status"],
            progress=1.0 if d["status"] == "COMPLETED" else 0.2,
            chunk_count=chunks,
            token_count=chunks * 100,
            progress_msg="boom" if d["status"] == "FAILED" else "",
        )

    def latest_parser_activity(
        self, ignore_running: frozenset[str] = frozenset(), *, max_age_s: float = 30.0
    ) -> float | None:
        """Like the real client: now if a document is RUNNING (except known-hung ones), otherwise
        the time of the newest COMPLETED/FAILED document anywhere (``parser_activity``)."""
        if any(
            d["status"] == "RUNNING" and did not in ignore_running for did, d in self.docs.items()
        ):
            return time.time()
        return self.parser_activity

    def get_document(self, dataset_id: str, doc_id: str) -> RemoteDoc | None:
        self._maybe_fail()
        d = self.docs.get(doc_id)
        if d is None:
            return None
        if d["status"] == "RUNNING":
            d["polls"] += 1
            if d["polls"] >= self.polls_until_done:
                self.parser_activity = time.time()
                if self.parse_outcome == "FAILED":
                    d["status"] = "FAILED"
                else:
                    d["status"] = "COMPLETED"
                    d["chunks"] = (
                        []
                        if self.parse_outcome == "EMPTY"
                        else [
                            {
                                "id": f"{doc_id}-c{i}",
                                "content": f"chunk {i} text",
                                "positions": [[i + 1, 0, 1, 0, 1]],
                                "document_id": doc_id,
                            }
                            for i in range(3)
                        ]
                    )
        return self._remote(doc_id)

    def set_meta_fields(self, dataset_id: str, doc_id: str, meta: dict[str, Any]) -> None:
        self.docs[doc_id]["meta"] = meta

    def start_parse(self, dataset_id: str, doc_id: str) -> None:
        self.parse_calls += 1
        self.docs[doc_id]["status"] = "RUNNING"

    def list_chunks(
        self, dataset_id: str, doc_id: str, *, page: int = 1, page_size: int = 100
    ) -> tuple[list[dict[str, Any]], int]:
        chunks = [] if self.es_lost else self.docs[doc_id]["chunks"]
        return chunks[(page - 1) * page_size : page * page_size], len(chunks)

    def retrieve(self, question: str, dataset_ids: list[str], **kw: Any) -> dict[str, Any]:
        self.last_retrieve = (question, kw)
        if kw.get("document_ids"):
            chunks = [c for did in kw["document_ids"] for c in self.docs[did]["chunks"][:1]]
            return {"chunks": chunks}
        return {"chunks": list(self.retrieve_results)}


async def _instant(_: float) -> None:
    return None


@pytest.fixture(autouse=True)
def _no_arxiv_delay(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(arxiv_mod.ARXIV_LIMITER, "min_interval_s", 0.0)
    monkeypatch.setattr(arxiv_mod, "DEFAULT_SLEEP", _instant)
    yield


@pytest.fixture
def fake_rf() -> FakeRagflow:
    return FakeRagflow()


@pytest.fixture
def lib(tmp_path: Path, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch) -> Library:
    cfg = Config.model_validate(
        {
            "library": {"home": str(tmp_path / "home"), "journal_mode": "WAL"},
            "ragflow": {"poll_interval_s": 0},
        }
    )
    library = Library(cfg, ragflow=fake_rf)  # type: ignore[arg-type]
    monkeypatch.setattr(
        Library,
        "embedding_health",
        lambda self, **kw: {"status": "ok", "fingerprint": dict(PINNED)},
    )
    # offline DNS: every host resolves to a public address
    pol = UrlPolicy(
        allowed_hosts=frozenset(cfg.library.approved_hosts),
        resolver=lambda host, port: ["93.184.216.34"],
    )
    trusted = UrlPolicy(allowed_hosts=None, resolver=lambda host, port: ["93.184.216.34"])
    monkeypatch.setattr(
        Library, "url_policy", lambda self, trusted_source=False: trusted if trusted_source else pol
    )
    return library


@pytest.fixture(autouse=True)
def _no_real_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit/contract tests must never reach the internet (respx intercepts above the socket)."""
    if request.node.get_closest_marker("live") or request.node.get_closest_marker("gpu"):
        return
    import ipaddress
    import socket

    real = socket.socket.connect

    def guarded(self: socket.socket, address: object) -> None:
        if isinstance(address, tuple) and address and isinstance(address[0], str):
            host = address[0]
            try:
                local = ipaddress.ip_address(host).is_loopback
            except ValueError:
                local = host == "localhost"
            if not local:
                raise AssertionError(f"test attempted real network access to {host}")
        return real(self, address)  # type: ignore[arg-type]

    monkeypatch.setattr(socket.socket, "connect", guarded)


@pytest.fixture(autouse=True)
def _private_rate_limits(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shared provider limiter keeps its state per user (~/.cache); tests never touch it."""
    from agent_native_research_library.search import base

    monkeypatch.setattr(base, "RATE_LIMIT_DIR", tmp_path_factory.mktemp("rate-limits"))


@pytest.fixture(autouse=True)
def _providers_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provider politeness delays/backoff are real in production, instant in unit tests."""
    from agent_native_research_library.search import (
        base,
        crossref,
        openalex,
        semantic_scholar,
        unpaywall,
    )

    for lim in (
        openalex.OPENALEX_LIMITER,
        crossref.CROSSREF_LIMITER,
        semantic_scholar.S2_LIMITER,
        unpaywall.UNPAYWALL_LIMITER,
    ):
        monkeypatch.setattr(lim, "min_interval_s", 0.0)
    monkeypatch.setitem(base.get_with_retry.__kwdefaults__, "sleep", _instant)
