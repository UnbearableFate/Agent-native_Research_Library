"""Library: the wired-up runtime (config, registry, archive, RAGFlow, embedding probe)."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import json
import os
from collections.abc import Coroutine, Iterator
from pathlib import Path
from typing import Any, TypeVar

import httpx

from .config import Config
from .embedding.model import DOCUMENT_FORMAT_VERSION, INSTRUCTION_VERSION
from .identifiers import InvalidIdentifier, parse_identifier
from .ragflow import PINNED_RAGFLOW_VERSION, RagflowClient, RagflowError
from .registry import Registry
from .security import UrlPolicy
from .storage import Archive, ensure_dirs

T = TypeVar("T")


class LibraryError(Exception):
    """A failure with a stable machine-readable ``code``; safe to show to agents."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class FingerprintMismatch(LibraryError):
    def __init__(self, message: str) -> None:
        super().__init__("fingerprint_mismatch", message)


def fingerprint_digest(fp: dict[str, Any]) -> str:
    blob = json.dumps(fp, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.blake2b(blob, digest_size=16).hexdigest()


class Library:
    def __init__(self, cfg: Config, *, ragflow: RagflowClient | None = None) -> None:
        self.cfg = cfg
        ensure_dirs(cfg.home)
        self.registry = Registry(cfg.registry_file, cfg.library.journal_mode)
        self.archive = Archive(cfg.home)
        self._ragflow = ragflow

    # -- clients -----------------------------------------------------------------
    def ragflow(self) -> RagflowClient:
        if self._ragflow is None:
            key = self.cfg.secret(self.cfg.ragflow.api_key_env)
            if not key:
                raise LibraryError(
                    "missing_secret",
                    f"environment variable {self.cfg.ragflow.api_key_env} is not set",
                )
            self._ragflow = RagflowClient(
                self.cfg.ragflow.base_url, key, self.cfg.ragflow.request_timeout_s
            )
        return self._ragflow

    def url_policy(self, *, trusted_source: bool = False) -> UrlPolicy:
        """Download policy. URLs typed by an agent/user must be on the approved host list;
        URLs reported by a metadata provider (OpenAlex/Unpaywall...) may point at any *public*
        host but keep every other check (HTTPS, public IPs, size cap, PDF validation)."""
        if trusted_source:
            return UrlPolicy(allowed_hosts=None)
        return UrlPolicy(allowed_hosts=frozenset(self.cfg.library.approved_hosts))

    # -- async bridge for sync callers (worker, CLI) --------------------------------
    @staticmethod
    def run(coro: Coroutine[Any, Any, T]) -> T:
        return asyncio.run(coro)

    # -- fingerprint --------------------------------------------------------------------
    def embedding_health(self, *, deep: bool = False) -> dict[str, Any]:
        try:
            r = httpx.get(
                self.cfg.embedding.base_url.rstrip("/") + "/healthz",
                params={"deep": "1"} if deep else None,
                timeout=self.cfg.embedding.timeout_s,
            )
            if r.status_code == 503:
                body = r.json()  # drift: the adapter refuses to serve and says why
                if isinstance(body, dict) and body.get("status") in ("drift", "loading"):
                    return body
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise LibraryError(
                "embedding_unavailable", f"embedding service not reachable: {type(e).__name__}"
            ) from e

    def current_fingerprint(self) -> dict[str, Any]:
        """Everything that decides whether stored vectors are comparable with new ones.

        Raises ``LibraryError`` if the embedding service is down or serves anything other
        than the pinned model: we fail clearly instead of embedding into another space.
        """
        h = self.embedding_health()
        emb = h.get("fingerprint") or {}
        c = self.cfg.embedding
        if h.get("status") == "drift":
            raise LibraryError(
                "embedding_drift",
                "the embedding runtime no longer reproduces the recorded golden vectors "
                f"({(h.get('golden') or {}).get('min_cosine')}); refusing to mix vector spaces. "
                "Restore the pinned environment (services/embedding) or rebuild the index.",
            )
        if h.get("status") != "ok":
            raise LibraryError("embedding_unavailable", "embedding service is not ready")
        if (emb.get("model_id"), emb.get("revision"), emb.get("dimension")) != (
            c.model_id,
            c.revision,
            c.dimension,
        ):
            raise FingerprintMismatch(
                f"embedding service serves {emb.get('model_id')}@{emb.get('revision')} "
                f"dim={emb.get('dimension')}, config pins {c.model_id}@{c.revision} dim={c.dimension}"
            )
        r = self.cfg.ragflow
        return {
            "embedding": emb,
            "query_instruction_version": INSTRUCTION_VERSION,
            "document_format_version": DOCUMENT_FORMAT_VERSION,
            "parser": {
                "name": self.cfg.parser.primary,
                "method": r.parse_method,
                "mineru_tier": self.cfg.parser.mineru_tier,
            },
            "chunker": {
                "chunk_token_size": r.chunk_token_size,
                "overlapped_percent": r.overlapped_percent,
                "filename_embd_weight": 0,
            },
            "ragflow": PINNED_RAGFLOW_VERSION,
        }

    def dataset_parser_config(self) -> dict[str, Any]:
        r = self.cfg.ragflow
        return {
            "Parser:HipSignsRhyme": {
                "pdf": {"parse_method": r.parse_method, "pages": [[1, 100000]]}
            },
            "GeneralChunker:SixApplesFall": {
                "chunk_token_size": r.chunk_token_size,
                "overlapped_percent": r.overlapped_percent,
                "delimiters": ["\n"],
                "image_context_size": 0,
                "table_context_size": 0,
                "parent_child": {"use_parent_child": False, "children_delimiter": "\n"},
            },
            # Do not blend the file name into chunk vectors (names are opaque IDs here).
            "Tokenizer:LegalReadersDecide": {
                "fields": "text",
                "filename_embd_weight": 0,
                "search_method": ["embedding", "full_text"],
            },
        }

    @contextlib.contextmanager
    def _dataset_creation_lock(self, name: str) -> Iterator[None]:
        """Cross-process exclusion for creating one dataset.

        RAGFlow's duplicate-name check is not atomic: several workers bootstrapping the same
        dataset at once each created their own copy (found by the load/kill test). The
        registry is the source of truth, so creation is serialised here and the registry row is
        re-read inside the lock.
        """
        d = self.cfg.home / "locks"
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        key = hashlib.blake2b(name.encode(), digest_size=8).hexdigest()
        fd = os.open(d / f"dataset-{key}.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)  # closing releases the lock, also if the process is killed

    def ensure_dataset(self, name: str) -> dict[str, Any]:
        """Registry-backed get-or-create. Verifies the stored fingerprint on every call."""
        fp = self.current_fingerprint()
        fid = fingerprint_digest(fp)
        row = self.registry.get_dataset(name)
        if row is None:
            with self._dataset_creation_lock(name):
                row = self.registry.get_dataset(name)  # another process may have created it
                if row is None:
                    return self._create_dataset(name, fp, fid)
        if row["fingerprint_id"] != fid:
            raise FingerprintMismatch(
                f"dataset {name!r} was built with fingerprint {row['fingerprint_id']} but the "
                f"current model/parser stack is {fid}. Create a new dataset (new name) and "
                "rebuild from the archive; do not mix vector spaces."
            )
        return row

    def _create_dataset(self, name: str, fp: dict[str, Any], fid: str) -> dict[str, Any]:
        rf = self.ragflow()
        try:
            remote = rf.find_dataset(name)
            if remote is None:
                remote = rf.create_dataset(
                    name,
                    self.cfg.ragflow.embedding_model_ref,
                    parser_config=self.dataset_parser_config(),
                )
            elif remote.get("embedding_model") != self.cfg.ragflow.embedding_model_ref:
                raise FingerprintMismatch(
                    f"remote dataset {name!r} uses {remote.get('embedding_model')!r}, expected "
                    f"{self.cfg.ragflow.embedding_model_ref!r}"
                )
        except RagflowError as e:
            raise LibraryError("ragflow_unavailable", str(e)) from e
        self.registry.put_dataset(name, remote["id"], fid, fp)
        return self.registry.get_dataset(name) or {}

    # -- identity -------------------------------------------------------------------------
    def resolve_paper_id(self, id_or_alias: str) -> str:
        """A registry ``paper_id`` or any verified alias (arxiv:/doi:/openreview:/URL...)."""
        s = id_or_alias.strip()
        is_id = len(s) == 32 and all(c in "0123456789abcdef" for c in s)
        if is_id and self.registry.get_paper(s) is not None:
            return s
        try:
            ident = parse_identifier(s)
        except InvalidIdentifier as e:
            raise LibraryError("invalid_identifier", str(e)) from e
        pid = self.registry.resolve_paper(ident.namespace.value, ident.value)
        if pid is None:
            raise LibraryError("not_found", f"no paper known for {ident}")
        return pid

    # -- paths ----------------------------------------------------------------------------
    def tmp_dir(self) -> Path:
        d = self.cfg.tmp_dir
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        return d
