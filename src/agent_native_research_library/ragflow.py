"""RAGFlow HTTP client, pinned to the v1.1.0 (Go) API surface.

All version-specific paths and field names live here (contract: ``reports/P0.md``). Every
call validates the HTTP status *and* the JSON ``code`` envelope. We never touch RAGFlow's
internal databases or object storage.
"""

from __future__ import annotations

import contextlib
import json as _json
import time
from dataclasses import dataclass
from typing import Any, BinaryIO

import httpx

from .security import redact

PINNED_RAGFLOW_VERSION = "v1.1.0"
API = "/api/v1"


class RagflowError(Exception):
    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        status: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(redact(message))
        self.code = code
        self.status = status
        self.retryable = retryable


MAX_RESPONSE_BYTES = 64 * 1024 * 1024  # one listing page; a larger body is not a listing


class DeadlineExhausted(RagflowError):
    """A bounded operation (a checkpoint listing) ran out of its total time; a late answer is
    discarded, never used."""

    def __init__(self, message: str = "deadline exhausted") -> None:
        super().__init__(message, retryable=True)


@dataclass(frozen=True)
class RemoteDoc:
    id: str
    name: str
    ingestion_status: str
    progress: float
    chunk_count: int
    token_count: int
    progress_msg: str

    @property
    def done(self) -> bool:
        return self.ingestion_status == "COMPLETED"

    @property
    def failed(self) -> bool:
        return self.ingestion_status in ("FAILED", "STOPPED")

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> RemoteDoc:
        return cls(
            id=d["id"],
            name=d.get("name", ""),
            ingestion_status=d.get("ingestion_status", ""),
            progress=float(d.get("progress") or 0),
            chunk_count=int(d.get("chunk_count") or 0),
            token_count=int(d.get("token_count") or 0),
            progress_msg=(d.get("progress_msg") or "")[-500:],
        )


def _is_document_miss(e: RagflowError) -> bool:
    return e.code == 102 and "own the document" in str(e)


class RagflowClient:
    def __init__(
        self, base_url: str, api_key: str, timeout: float = 60.0, client: httpx.Client | None = None
    ) -> None:
        # never through a proxy of the environment: it would see the key and the text
        self._client = client or httpx.Client(base_url=base_url, timeout=timeout, trust_env=False)
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._activity_memo: tuple[float, frozenset[str], float | None] | None = None

    def close(self) -> None:
        self._client.close()

    # -- plumbing ------------------------------------------------------------------
    def _call(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json: Any = None,
        files: Any = None,
        timeout: float | None = None,
        deadline: float | None = None,
    ) -> Any:
        if deadline is not None:
            return self._call_until(method, path, params, deadline)
        try:
            r = self._client.request(
                method,
                API + path,
                params=params,
                json=json,
                files=files,
                headers=self._headers,
                # None means the client's configured timeout, never "no timeout"
                timeout=httpx.USE_CLIENT_DEFAULT if timeout is None else timeout,
            )
        except (httpx.TimeoutException, httpx.TransportError) as e:
            raise RagflowError(f"{method} {path}: {type(e).__name__}", retryable=True) from e
        return self._body(method, path, r.status_code, r.content)

    def _call_until(self, method: str, path: str, params: dict | None, deadline: float) -> Any:
        """A request bounded by an absolute ``deadline`` (``time.monotonic()``): the response is
        streamed and the deadline checked after every piece, so a responder that trickles bytes
        cannot keep the read alive past it; the connection is closed when it expires. Each read
        waits at most the time that was left when the request started."""
        left = deadline - time.monotonic()
        if left <= 0:
            raise DeadlineExhausted(f"{method} {path}: deadline exhausted")
        buf = bytearray()
        try:
            with self._client.stream(
                method, API + path, params=params, headers=self._headers, timeout=left
            ) as r:
                for piece in r.iter_bytes():
                    buf += piece
                    if time.monotonic() > deadline:
                        raise DeadlineExhausted(f"{method} {path}: response late at the deadline")
                    if len(buf) > MAX_RESPONSE_BYTES:
                        raise RagflowError(f"{method} {path}: response too large", retryable=False)
                status = r.status_code
        except (httpx.TimeoutException, httpx.TransportError) as e:
            if time.monotonic() >= deadline:
                raise DeadlineExhausted(f"{method} {path}: deadline exhausted") from e
            raise RagflowError(f"{method} {path}: {type(e).__name__}", retryable=True) from e
        return self._body(method, path, status, bytes(buf))

    def _body(self, method: str, path: str, status: int, content: bytes) -> Any:
        if status >= 500 or status == 429:
            raise RagflowError(f"{method} {path}: HTTP {status}", status=status, retryable=True)
        try:
            body = _json.loads(content)
        except ValueError as e:
            raise RagflowError(  # a proxy/gateway page or truncated body: transient
                f"{method} {path}: non-JSON response (HTTP {status})",
                status=status,
                retryable=True,
            ) from e
        code = body.get("code") if isinstance(body, dict) else None
        if status >= 400 or code != 0:
            raise RagflowError(
                f"{method} {path}: code={code} {body.get('message') if isinstance(body, dict) else ''}",
                code=code,
                status=status,
                # RAGFlow reports server-side failures as HTTP 200 + code 100 (exception) / 500
                retryable=code in (100, 500),
            )
        return body

    # -- health --------------------------------------------------------------------
    def health(self) -> dict[str, Any]:
        r = self._client.get(API + "/system/healthz", timeout=10)
        r.raise_for_status()
        return r.json()

    # -- datasets ------------------------------------------------------------------
    def find_dataset(self, name: str) -> dict[str, Any] | None:
        body = self._call("GET", "/datasets", params={"name": name, "page_size": 100})
        # exact match only; the API may suffix duplicates
        found = [d for d in body.get("data") or [] if d.get("name") == name]
        if len(found) > 1:
            # Never pick one arbitrarily: vectors and documents may be split between them.
            raise RagflowError(
                f"{len(found)} datasets named {name!r} exist in RAGFlow "
                f"({', '.join(d.get('id', '?') for d in found)}); an operator must delete the "
                "extra, empty ones (a concurrent first-time creation does this)"
            )
        return found[0] if found else None

    def create_dataset(
        self,
        name: str,
        embedding_model_ref: str,
        *,
        parser_config: dict[str, Any] | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        """Create a dataset; parser configuration and description are set right after, through the
        update endpoint (RAGFlow 1.x takes neither at creation). If that update fails, or the
        description does not read back, the new dataset is deleted and the error raised, so no
        half-configured dataset is left for a later run to adopt."""
        body = self._call(
            "POST",
            "/datasets",
            json={
                "name": name,
                "parse_type": 1,
                "parser_id": "general",
                "embedding_model": embedding_model_ref,
                "language": "English",
            },
        )
        ds = body["data"]
        if ds.get("name") != name:  # duplicate-name suffixing: refuse, never adopt a stray dataset
            self.delete_datasets([ds["id"]])
            raise RagflowError(f"dataset name collision: asked {name!r}, got {ds.get('name')!r}")
        fields: dict[str, Any] = {}
        if parser_config:
            fields["parser_config"] = parser_config
        if description is not None:
            fields["description"] = description
        if fields:
            try:
                self.update_dataset(ds["id"], **fields)
                ds = self.get_dataset(ds["id"])
                if description is not None and ds.get("description") != description:
                    raise RagflowError(
                        f"dataset {name!r}: the description did not read back after the update"
                    )
            except BaseException:
                with contextlib.suppress(Exception):
                    self.delete_datasets([ds["id"]])
                raise
        return ds

    def get_dataset(self, dataset_id: str) -> dict[str, Any]:
        body = self._call("GET", "/datasets", params={"id": dataset_id})
        data = body.get("data") or []
        if not data:
            raise RagflowError(f"dataset {dataset_id} not found", code=102)
        return data[0]

    def update_dataset(self, dataset_id: str, **fields: Any) -> None:
        self._call("PUT", f"/datasets/{dataset_id}", json=fields)

    def delete_datasets(self, ids: list[str]) -> None:
        self._call("DELETE", "/datasets", json={"ids": ids})

    # -- documents ------------------------------------------------------------------
    def find_document_by_name(self, dataset_id: str, name: str) -> RemoteDoc | None:
        try:
            body = self._call(
                "GET", f"/datasets/{dataset_id}/documents", params={"name": name, "page_size": 50}
            )
        except RagflowError as e:
            # v1.1.0 answers a name filter with no match as code 102 "you don't own the document".
            if _is_document_miss(e):
                return None
            raise
        for d in (body.get("data") or {}).get("docs") or []:
            if d.get("name") == name:
                return RemoteDoc.from_json(d)
        return None

    def latest_parser_activity(
        self, ignore_running: frozenset[str] = frozenset(), *, max_age_s: float = 30.0
    ) -> float | None:
        """When did RAGFlow's (shared) parser last do something? Epoch seconds, or None if no
        document anywhere has ever been parsed. Now, if a document is RUNNING right now (except those
        in ``ignore_running``: tasks the caller already knows are hung, judged by their own
        ``update_time`` instead). Otherwise the newest ``update_time`` of a COMPLETED or FAILED
        document in any dataset this key can see.

        Durable evidence rather than a snapshot: RAGFlow runs one task at a time, so a sample taken
        between two tasks sees nothing RUNNING although the parser is busy. Memoised for
        ``max_age_s`` because every waiting document asks the same question on every poll."""
        now = time.monotonic()
        memo = self._activity_memo
        if memo and memo[1] == ignore_running and now - memo[0] < max_age_s:
            return memo[2]
        latest = self._scan_parser_activity(ignore_running)
        self._activity_memo = (now, ignore_running, latest)
        return latest

    def _scan_parser_activity(self, ignore_running: frozenset[str]) -> float | None:
        latest: float | None = None
        for ds_id in self._all_dataset_ids():
            for run in ("RUNNING", "COMPLETED", "FAILED"):
                for d in self._documents_by_run(ds_id, run):
                    if run == "RUNNING" and d.get("id") not in ignore_running:
                        return time.time()  # busy right now
                    ts = d.get("update_time")
                    if isinstance(ts, int | float) and ts > 0:
                        latest = max(latest or 0.0, ts / 1000.0)
        return latest

    def _all_dataset_ids(self) -> list[str]:
        ids: list[str] = []
        for page in range(1, 11):
            data = self._call("GET", "/datasets", params={"page": page, "page_size": 100}).get(
                "data"
            )
            rows = data or []
            ids += [d["id"] for d in rows]
            if len(rows) < 100:
                break
        return ids

    def _documents_by_run(self, dataset_id: str, run: str) -> list[dict[str, Any]]:
        try:
            body = self._call(
                "GET",
                f"/datasets/{dataset_id}/documents",
                params={
                    "run": run,
                    "page_size": 20 if run == "RUNNING" else 1,
                    "orderby": "update_time",
                    "desc": "true",
                },
            )
        except RagflowError as e:
            if _is_document_miss(e):  # v1.1.0 may answer "no match" with code 102
                return []
            raise
        return list((body.get("data") or {}).get("docs") or [])

    def upload_document(self, dataset_id: str, file: BinaryIO, remote_name: str) -> RemoteDoc:
        body = self._call(
            "POST",
            f"/datasets/{dataset_id}/documents",
            files={"file": (remote_name, file, "application/pdf")},
            timeout=300,
        )
        items = body.get("data") or []
        if len(items) != 1 or items[0].get("name") != remote_name:
            # RAGFlow auto-renames duplicate names ("x(1).pdf"): that means a double upload.
            raise RagflowError(
                f"unexpected upload result for {remote_name!r}: {[i.get('name') for i in items]}"
            )
        return RemoteDoc.from_json(items[0])

    def get_document(self, dataset_id: str, doc_id: str) -> RemoteDoc | None:
        try:
            body = self._call("GET", f"/datasets/{dataset_id}/documents", params={"id": doc_id})
        except RagflowError as e:
            if _is_document_miss(e):  # v1.1.0: a missing id is code 102, not an empty list
                return None
            raise
        docs = (body.get("data") or {}).get("docs") or []
        return RemoteDoc.from_json(docs[0]) if docs else None

    def set_meta_fields(self, dataset_id: str, doc_id: str, meta: dict[str, Any]) -> None:
        self._call(
            "PATCH", f"/datasets/{dataset_id}/documents/{doc_id}", json={"meta_fields": meta}
        )

    def start_parse(self, dataset_id: str, doc_id: str) -> None:
        self._call("POST", f"/datasets/{dataset_id}/chunks", json={"document_ids": [doc_id]})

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
        body = self._call(
            "GET",
            f"/datasets/{dataset_id}/documents/{doc_id}/chunks",
            params={"page": page, "page_size": page_size},
            timeout=timeout,
            deadline=deadline,
        )
        data = body.get("data") or {}
        return data.get("chunks") or [], int(data.get("total") or 0)

    # -- retrieval ------------------------------------------------------------------
    def retrieve(
        self,
        question: str,
        dataset_ids: list[str],
        *,
        page_size: int = 30,
        keywords_similarity_weight: float = 0.5,
        similarity_threshold: float = 0.0,
        document_ids: list[str] | None = None,
        metadata_condition: dict[str, Any] | None = None,
        rerank_candidates_count: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "question": question,
            "dataset_ids": dataset_ids,
            "page": 1,
            "page_size": page_size,
            "similarity_threshold": similarity_threshold,
            "keywords_similarity_weight": keywords_similarity_weight,
        }
        if document_ids:
            payload["document_ids"] = document_ids
        if metadata_condition:
            payload["metadata_condition"] = metadata_condition
        if (
            rerank_candidates_count is not None
        ):  # the server default is 64; page_size may not exceed it
            payload["rerank_candidates_count"] = rerank_candidates_count
        body = self._call("POST", "/retrieval", json=payload)
        return body["data"]
