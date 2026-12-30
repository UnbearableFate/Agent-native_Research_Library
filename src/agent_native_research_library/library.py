"""Library: the wired-up runtime (config, registry, archive, RAGFlow, embedding probe)."""

from __future__ import annotations

import contextlib
import fcntl
import functools
import hashlib
import json
import os
import pwd
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx

from .config import Config
from .embedding.model import DOCUMENT_FORMAT_VERSION, INSTRUCTION_VERSION, Role
from .errors import DatasetNotOurs, LibraryMoved
from .errors import LibraryError as LibraryError  # re-exported: callers import it from here
from .identifiers import InvalidIdentifier, parse_identifier
from .ragflow import PINNED_RAGFLOW_VERSION, RagflowClient, RagflowError
from .registry import Registry
from .storage import Archive, check_registry, data_dir, ensure_dirs, shared


class FingerprintMismatch(LibraryError):
    def __init__(self, message: str) -> None:
        super().__init__("fingerprint_mismatch", message)


_MARKER = re.compile(r"research-library library_id=([0-9a-f]{32})\b")


def dataset_marker(library_id: str) -> str:
    """The text a library writes into the description of its RAGFlow dataset (ADR 0011 D9)."""
    return f"research-library library_id={library_id}"


def dataset_owner(remote: dict[str, Any]) -> str | None:
    """The library id in a RAGFlow dataset's description, or None when it carries no marker."""
    m = _MARKER.search(str(remote.get("description") or ""))
    return m.group(1) if m else None


def fingerprint_digest(fp: dict[str, Any]) -> str:
    blob = json.dumps(fp, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.blake2b(blob, digest_size=16).hexdigest()


MOVED_TO_FILE = "MOVED_TO"
"""Written into the old home by ``relocate``: it outlives the deletion of the old registry, so a
process started later with the old config is turned away instead of creating an empty library."""


def _error_code(response: Any) -> str | None:
    """The ``error.code`` of an embedding service error response, if it has that shape."""
    try:
        return str(response.json()["error"]["code"])
    except (ValueError, KeyError, TypeError):
        return None


def unix_uid() -> int:
    uid = os.getuid()
    if uid != os.geteuid():
        raise LibraryError("uid_mismatch", "Real and effective Unix user IDs must match")
    return uid


class Library:
    def __init__(self, cfg: Config, *, ragflow: RagflowClient | None = None) -> None:
        self.actor_uid = unix_uid()
        self.cfg = cfg
        tomb = cfg.home.expanduser() / MOVED_TO_FILE
        if tomb.is_file() and not cfg.registry_file.exists():
            raise LibraryMoved(tomb.read_text(encoding="utf-8").strip() or "?", done=True)
        if cfg.registry_file.exists():
            check_registry(cfg.registry_file)  # while its folder still shows whose it is
        ensure_dirs(cfg.home)
        self.registry = Registry(cfg.registry_file, cfg.library.journal_mode)
        self.archive = Archive(cfg.home)
        self._ragflow = ragflow
        self._owned: set[str] = set()  # RAGFlow dataset ids whose marker this process checked

    def actor(self) -> dict[str, int | str | None]:
        try:
            login = pwd.getpwuid(self.actor_uid).pw_name
        except (KeyError, OSError):
            login = None
        return {"uid": self.actor_uid, "login": login}

    # -- clients -----------------------------------------------------------------
    def ragflow(self) -> RagflowClient:
        if not self.cfg.ragflow.enabled:
            raise LibraryError("ragflow_unavailable", "RAGFlow disabled by configuration")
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

    # -- fingerprint --------------------------------------------------------------------
    def embedding_health(self, *, deep: bool = False) -> dict[str, Any]:
        try:
            r = self._embedder.get("/healthz", params={"deep": "1"} if deep else None)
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

    @functools.cached_property
    def _embedder(self) -> httpx.Client:
        c = self.cfg.embedding
        # never through a proxy of the environment: it would see the key and the text
        return httpx.Client(base_url=c.base_url, timeout=c.timeout_s, trust_env=False)

    def _embedding(self, method: str, path: str, **kw: Any) -> httpx.Response:
        """The embedding service's answer. The key goes along if one is set; a local service may
        need none."""
        c = self.cfg.embedding
        key = self.cfg.secret(c.api_key_env)
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        r = self._embedder.request(method, path, headers=headers, **kw)
        if r.status_code == 401:
            how = "refuses" if key else "needs"
            raise LibraryError(
                "missing_secret", f"the embedding service {how} the key in {c.api_key_env}"
            )
        return r

    def check_embedding_key(self) -> None:
        """Raise ``missing_secret`` if the embedding service refuses this client. Sends no text."""
        try:
            self._embedding("GET", "/v1/models").raise_for_status()
        except httpx.HTTPError as e:
            raise LibraryError(
                "embedding_unavailable", f"embedding service failed: {type(e).__name__}"
            ) from e

    def encode(self, texts: list[str], role: Role) -> tuple[list[list[float]], str]:
        """Unit vectors of ``texts`` from the pinned runtime, which adds the instruction of
        ``role``, and that runtime's fingerprint id. A drifted or other model raises an error
        that is no outage, so that no vector of another space is compared or stored."""
        import numpy as np  # late: it starts a thread per core, only vectors need it

        runtime = str(self.pinned_runtime().get("fingerprint_id"))
        try:
            asked = {"role": role.value, "texts": texts}
            r = self._embedding("POST", "/internal/encode", json=asked)
            if r.status_code == 413:
                raise LibraryError("embedding_input_too_long", "an input exceeds the token limit")
            if r.status_code == 503 and _error_code(r) == "embedding_drift":
                raise LibraryError("embedding_drift", "the embedding service refuses: it drifted")
            r.raise_for_status()
            body = r.json()
            vectors, made_by = body["vectors"], str(body["fingerprint_id"])
            finite = bool(np.isfinite(np.asarray(vectors, dtype=np.float32)).all())
        except (httpx.HTTPError, ValueError, KeyError) as e:
            raise LibraryError(
                "embedding_unavailable", f"embedding service failed: {type(e).__name__}"
            ) from e
        if made_by != runtime:
            raise LibraryError("embedding_drift", "the embedding runtime changed during a request")
        if not finite:
            raise LibraryError("embedding_drift", "the embedding runtime returns no usable vectors")
        return vectors, made_by

    def pinned_runtime(self) -> dict[str, Any]:
        """The embedding service's health, only while it serves the pinned model.

        Raises ``LibraryError`` if the service is down or serves anything else: we fail clearly
        instead of embedding into another space.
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
        return h

    def current_fingerprint(self) -> dict[str, Any]:
        """Everything that decides whether stored vectors are comparable with new ones."""
        emb = self.pinned_runtime().get("fingerprint") or {}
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
    def exclusive(self, name: str) -> Iterator[None]:
        """Wait for a lock of this library that one process holds at a time."""
        d = self.cfg.home / "locks"
        data_dir(d, self.cfg.home)
        fd = os.open(d / f"{name}.lock", os.O_CREAT | os.O_RDWR, 0o660 if shared(d) else 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)  # closing releases the lock, also if the process is killed

    def ensure_dataset(self, name: str, *, claim: bool = True) -> dict[str, Any]:
        """Registry-backed get-or-create. Verifies the stored fingerprint on every call, and, once
        per process, that the RAGFlow dataset is this library's (ADR 0011 D9). ``claim=False``
        (``doctor``) checks a known dataset without marking or refusing it."""
        fp = self.current_fingerprint()
        fid = fingerprint_digest(fp)
        row = self.registry.get_dataset(name)
        if row is None:
            # RAGFlow's duplicate-name check is not atomic: several workers bootstrapping the same
            # dataset at once each created their own copy (found by the load/kill test).
            key = hashlib.blake2b(name.encode(), digest_size=8).hexdigest()
            with self.exclusive(f"dataset-{key}"):
                row = self.registry.get_dataset(name)  # another process may have created it
                if row is None:
                    return self._create_dataset(name, fp, fid)
        if row["fingerprint_id"] != fid:
            raise FingerprintMismatch(
                f"dataset {name!r} was built with fingerprint {row['fingerprint_id']} but the "
                f"current model/parser stack is {fid}. Create a new dataset (new name) and "
                "rebuild from the archive; do not mix vector spaces."
            )
        if claim:
            try:
                self.claim_dataset(name)
            except RagflowError as e:
                raise LibraryError("ragflow_unavailable", str(e)) from e
        return row

    def claim_dataset(self, name: str) -> dict[str, Any] | None:
        """The registry's dataset ``name``, verified once per process as this library's (marked
        if it carries no marker, refused if it carries another's); None when the registry has
        none. Nothing is created and the embedding service is not asked. ``RagflowError`` means
        RAGFlow could not answer for this dataset (``retryable`` tells an outage from a miss)."""
        row = self.registry.get_dataset(name)
        if row is not None and row["ragflow_id"] not in self._owned:
            self._claim_dataset(name, row["ragflow_id"])
        return row

    def _claim_dataset(self, name: str, dataset_id: str) -> None:
        """First use in this process of a dataset the registry knows: mark it as this library's
        if it carries no marker (how a dataset created before the marker existed gets one); refuse
        it if it carries another library's."""
        me = self.registry.library_id()
        rf = self.ragflow()
        remote = rf.get_dataset(dataset_id)
        owner = dataset_owner(remote)
        if owner is None:
            old = str(remote.get("description") or "").strip()
            mark = dataset_marker(me)
            rf.update_dataset(dataset_id, description=f"{old}\n{mark}" if old else mark)
            if dataset_owner(rf.get_dataset(dataset_id)) != me:
                # an observed wrong or missing marker is an ownership question, not an
                # outage: never degraded to a local-only search result
                raise LibraryError(
                    "dataset_ownership_unverified",
                    f"dataset {name!r}: the library marker did not read back after the update",
                )
        elif owner != me:
            raise DatasetNotOurs(name, dataset_id, owner, me)
        self._owned.add(dataset_id)

    def _create_dataset(self, name: str, fp: dict[str, Any], fid: str) -> dict[str, Any]:
        """Create the dataset with this library's marker; adopt an existing one of that name only
        when the marker names this library (a creation interrupted before it was recorded)."""
        me = self.registry.library_id()
        rf = self.ragflow()
        try:
            remote = rf.find_dataset(name)
            if remote is None:
                remote = rf.create_dataset(
                    name,
                    self.cfg.ragflow.embedding_model_ref,
                    parser_config=self.dataset_parser_config(),
                    description=dataset_marker(me),
                )
            elif dataset_owner(remote) != me:
                raise DatasetNotOurs(name, remote["id"], dataset_owner(remote), me)
            elif remote.get("embedding_model") != self.cfg.ragflow.embedding_model_ref:
                raise FingerprintMismatch(
                    f"remote dataset {name!r} uses {remote.get('embedding_model')!r}, expected "
                    f"{self.cfg.ragflow.embedding_model_ref!r}"
                )
        except RagflowError as e:
            raise LibraryError("ragflow_unavailable", str(e)) from e
        self.registry.put_dataset(name, remote["id"], fid, fp)
        self._owned.add(remote["id"])
        return self.registry.get_dataset(name) or {}

    # -- identity -------------------------------------------------------------------------
    def resolve_paper_id(self, id_or_alias: str) -> str:
        """A registry ``paper_id`` or any verified alias (arxiv:/doi:/openreview:/URL...)."""
        s = id_or_alias.strip()
        is_id = len(s) == 32 and all(c in "0123456789abcdef" for c in s)
        if is_id and self.registry.has_paper(s):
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
        data_dir(d, self.cfg.home)
        return d
