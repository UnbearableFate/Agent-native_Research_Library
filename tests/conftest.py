from __future__ import annotations

import hashlib
import itertools
import math
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, BinaryIO

import pytest

from agent_native_research_library import config, registry, survey_intake
from agent_native_research_library.config import Config
from agent_native_research_library.identifiers import parse_identifier
from agent_native_research_library.library import Library
from agent_native_research_library.ragflow import RagflowError, RemoteDoc
from agent_native_research_library.text_index import _terms
from agent_native_research_library.worker import Worker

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

    def upload_document(self, dataset_id: str, file: BinaryIO, remote_name: str) -> RemoteDoc:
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
        self,
        dataset_id: str,
        doc_id: str,
        *,
        page: int = 1,
        page_size: int = 100,
        timeout: float | None = None,
        deadline: float | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        self.list_calls = getattr(self, "list_calls", 0) + 1
        chunks = [] if self.es_lost else self.docs[doc_id]["chunks"]
        return chunks[(page - 1) * page_size : page * page_size], len(chunks)

    def retrieve(self, question: str, dataset_ids: list[str], **kw: Any) -> dict[str, Any]:
        self.last_retrieve = (question, kw)
        if kw.get("document_ids"):
            chunks = [c for did in kw["document_ids"] for c in self.docs[did]["chunks"][:1]]
            return {"chunks": chunks}
        return {"chunks": list(self.retrieve_results)}


@pytest.fixture
def fake_rf() -> FakeRagflow:
    return FakeRagflow()


@pytest.fixture
def lib(tmp_path: Path, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch) -> Library:
    cfg = Config.model_validate(
        {
            "library": {
                "home": str(tmp_path / "home"),
                "journal_mode": "WAL",
                "import_dirs": [str(tmp_path / "inbox")],
            },
            "ragflow": {"poll_interval_s": 0},
        }
    )
    library = Library(cfg, ragflow=fake_rf)  # type: ignore[arg-type]
    monkeypatch.setattr(
        Library,
        "embedding_health",
        lambda self, **kw: {"status": "ok", "fingerprint": dict(PINNED), "fingerprint_id": "fake"},
    )
    monkeypatch.setattr(Library, "encode", fake_encode)
    monkeypatch.setattr(Library, "check_embedding_key", lambda self: None)
    return library


def fake_encode(self: Library, texts: list[str], role: object) -> tuple[list[list[float]], str]:
    """Bag-of-words unit vectors: texts that share words are close. Made by the runtime the
    health check names."""
    out = []
    for text in texts:
        v = [0.0] * 64
        for term in _terms(text):
            v[hashlib.blake2b(term.encode(), digest_size=2).digest()[0] % 64] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append([x / norm for x in v])
    return out, str(self.embedding_health()["fingerprint_id"])


@pytest.fixture
def indexed(lib: Library) -> tuple[Library, str]:
    """The library with one indexed PDF, and its paper."""
    r = submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)
    assert r["version_state"] == "indexed"
    return lib, r["paper_id"]


@pytest.fixture
def older_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[int], AbstractContextManager[None]]:
    """What is opened within ``older_release(17)`` is opened by a release with migrations 1 to 17."""

    @contextmanager
    def release(schema: int) -> Iterator[None]:
        package = tmp_path / f"release-{schema}"
        (package / "migrations").mkdir(parents=True)
        for sql in Path(registry.__file__).with_name("migrations").glob("*.sql"):
            if int(sql.name[:4]) <= schema:
                (package / "migrations" / sql.name).symlink_to(sql)
        with monkeypatch.context() as patch:
            patch.setattr(registry.resources, "files", lambda _: package)
            yield

    return release


@pytest.fixture(autouse=True)
def _no_service_config(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tests select their own config and never read the host's /etc/anrl/config.yaml, not even in
    a subprocess: the variable points at a missing file unless a test selects one."""
    missing = tmp_path_factory.getbasetemp() / "no-service.yaml"
    monkeypatch.setenv("RESEARCH_LIBRARY_CONFIG", str(missing))
    monkeypatch.setattr(config, "DEFAULT_CONFIG", missing)


@pytest.fixture(autouse=True)
def _no_real_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit/contract tests must never reach the internet (respx intercepts above the socket)."""
    if request.node.get_closest_marker("live"):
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


def attach(
    lib: Library, version_id: str, digest: str, *, retrieved_at: str = "2026-01-01T00:00:00Z"
) -> str:
    """Record an archived file for a version, without the file. The version that holds the digest."""
    holder, _ = lib.registry.attach_artifact(
        version_id,
        digest=digest,
        path="x",
        size=1,
        final_url="u",
        retrieved_at=retrieved_at,
        warnings=[],
        license_=None,
    )
    return holder


def submit_pdf(
    lib: Library,
    identifier: str = "arxiv:2402.12345v2",
    *,
    project: str = "fixture",
    agent: str = "fixture",
    data: bytes | None = None,
    wait: bool = False,
    timeout: float = 6.0,
) -> dict[str, Any]:
    """Feed an actual survey PDF to the same durable intake used by MCP."""
    ident = parse_identifier(identifier)
    label = ident.version or "v2"
    body = data if data is not None else make_pdf(label)
    digest = hashlib.blake2b(body, digest_size=16).hexdigest()
    inbox = lib.cfg.library.import_dirs[0]
    inbox.mkdir(parents=True, exist_ok=True)
    path = inbox / f"{digest}.pdf"
    with NamedTemporaryFile(dir=inbox, delete=False) as tmp:
        tmp.write(body)
    Path(tmp.name).replace(path)
    item = {
        "item_id": "pdf",
        "source_kind": "paper",
        "media_type": "application/pdf",
        "source_url": f"https://arxiv.org/abs/{ident.value}{label}",
        "identifiers": [str(ident)],
        "title": "A Test Paper",
        "authors": ["Ada Lovelace"],
        "version_label": label,
        "path": str(path),
        "agent": agent,
    }
    sid = f"test-{ident.value}-{label}-{digest}"
    receipt = survey_intake.submit_survey(lib, sid, project, [item])["items"][0]
    assert receipt["status"] == "accepted", receipt
    jid = receipt["job_id"]
    if wait:
        Worker(lib).run_until([jid], timeout, poll_s=0.01)
    job = lib.registry.get_job(jid)
    result = job.get("result") or {}
    out = dict(receipt, **result, state=job["state"])
    if index_id := result.get("index_job_id"):
        index = lib.registry.get_job(index_id)
        out.update(
            index_state=index["state"],
            index_error=index["error"],
            index_error_code=index["error_code"],
        )
    if vid := result.get("version_id"):
        version = lib.registry.get_version(vid)
        out.update(
            version_state=version["state"],
            integrity=version["integrity"],
            local_path=version["path"],
        )
    return out
