"""Native text of archived born-digital PDFs: extracted by the worker, read from a local cache.

Only the worker extracts (``native_extract`` jobs, after a PDF is bound to a version); every read
path (``read_paper``, quote checks, audits, novelty state) reads the cache and never starts a
parser. Extraction runs PDFium in a bounded subprocess (``native_child``) on the archived bytes,
which it hashes itself; the parent publishes the page files and a manifest atomically:

    <home>/native/pdfium/<dd>/<digest>/<generation>/manifest.json
                                                    p00001.txt ...

``generation`` is a BLAKE2b key of the engine, its build and the settings that change the output.
A directory whose name is not a generation key (``<generation>.revoked-<time>-<random>``,
``<generation>.corrupt-<time>-<pid>-<random>``) is never served. An entry is served only after every page file
matched its manifest hash (``load``); a corrupt entry is skipped in favour of an intact one of
another build, and repair (``extract``, ``backfill``) re-extracts it. A build change does not
invalidate an intact entry: it is served with its real build in its provenance until the new
generation is published (``research-library native backfill``). Deleting the cache only makes
checks pending again; it never touches stored evidence.

Each page carries the starts of its layout regions (``breaks``); quote matching treats regions,
pages and gaps as hard borders.

The cache is derived data. It is not a version, says nothing about ``versions.state`` or the
semantic index, and a page that is not a gap is not proof of correct reading order.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.metadata
import importlib.util
import json
import logging
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from .errors import LibraryError
from .library import Library
from .native_child import GAP_MIN_CHARS, NORMALIZATION, write_all
from .schemas import JobState, utcnow
from .storage import _fsync_path, data_dir, shared

log = logging.getLogger("research_library.native")

ENGINE = "pypdfium2"
JOB_TYPE = "native_extract"
FORMAT = 2  # 2: per-page layout region starts (``breaks``)
_GEN = re.compile(r"^[0-9a-f]{16}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
USABLE_GAPS = (None, "truncated")  # a truncated page still delivers text (partially)
MAX_GAPS = 100  # gap pages one answer lists; ``gap_pages_more`` counts the others


class NativeCorrupt(Exception):
    """A published entry failed verification while it was read."""


class CacheIOError(OSError):
    """The cache filesystem failed (in the parent or the extraction child): retried."""


# -- identity of the engine and the settings --------------------------------------------------
@cache
def engine_identity() -> dict[str, str]:
    """pypdfium2 and PDFium versions, read from package metadata without loading PDFium. Kept for
    the process: a pass over the library asks once per PDF."""
    version = importlib.metadata.version("pypdfium2")
    spec = importlib.util.find_spec("pypdfium2_raw")
    pdfium = "unknown"
    if spec and spec.origin:
        try:
            info = json.loads((Path(spec.origin).parent / "version.json").read_text())
            pdfium = f"{info['major']}.{info['minor']}.{info['build']}.{info['patch']}"
        except (OSError, ValueError, KeyError):
            pass
    return {"engine": ENGINE, "engine_version": version, "pdfium": pdfium}


def settings(lib: Library) -> dict[str, Any]:
    """The extraction settings that change what an entry contains (part of the generation)."""
    n = lib.cfg.native
    return {
        "max_pages": n.max_pages,
        "max_page_chars": n.max_page_chars,
        "max_output_bytes": n.max_output_bytes,
        "gap_min_chars": GAP_MIN_CHARS,
        "normalization": NORMALIZATION,
        **({"ocr": "rapidocr-1.4.4-directml-sparse-v1"} if n.directml_python else {}),
    }


def generation(lib: Library) -> str:
    blob = json.dumps({**engine_identity(), "settings": settings(lib)}, sort_keys=True)
    return hashlib.blake2b(blob.encode(), digest_size=8).hexdigest()


def job_key(version_id: str, gen: str) -> str:
    return f"native:{version_id}:{gen}"


def _root(lib: Library) -> Path:
    return lib.cfg.native_dir / "pdfium"


def _digest_dir(lib: Library, digest: str) -> Path:
    if not _DIGEST.fullmatch(digest):
        raise ValueError("invalid digest")
    return _root(lib) / digest[:2] / digest


def _check(manifest: dict[str, Any]) -> str:
    body = {k: v for k, v in manifest.items() if k != "check"}
    blob = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.blake2b(blob.encode(), digest_size=16).hexdigest()


# -- reading the cache (read paths: no extraction, no writes) ---------------------------------
@dataclass
class NativeText:
    digest: str
    generation: str
    current: bool
    manifest: dict[str, Any]
    root: Path
    _texts: dict[int, str] | None = None  # verified page texts read so far

    @property
    def pages(self) -> list[dict[str, Any]]:
        return list(self.manifest["pages"])

    def provenance(self) -> dict[str, Any]:
        m = self.manifest
        gaps = [p["page"] for p in m["pages"] if p["gap"] is not None]
        return {
            "engine": m["engine"],
            **(
                {
                    "ocr": m["settings"]["ocr"],
                    "ocr_pages": [p["page"] for p in m["pages"] if p.get("ocr")],
                }
                if "ocr" in m["settings"]
                else {}
            ),
            "engine_version": m["engine_version"],
            "pdfium": m["pdfium"],
            "generation": self.generation,
            "build_current": self.current,
            "normalization": m["settings"]["normalization"],
            "page_count": m["page_count"],
            "truncated": m["truncated"],
            "gap_pages": gaps[:MAX_GAPS],
            **({"gap_pages_more": len(gaps) - MAX_GAPS} if len(gaps) > MAX_GAPS else {}),
            "extracted_at": m["created_at"],
        }

    def page_text(self, n: int) -> str | None:
        """The verified text of physical page ``n`` (1-based), or None when the page has no file
        (a page beyond a limit or with an extraction error)."""
        entry = self.manifest["pages"][n - 1]
        if not entry.get("file"):
            return None
        if self._texts is not None and n in self._texts:
            return self._texts[n]
        try:
            data = (self.root / entry["file"]).read_bytes()
        except OSError as exc:
            raise NativeCorrupt(f"page {n} file unreadable") from exc
        if len(data) != entry["bytes"] or (
            hashlib.blake2b(data, digest_size=16).hexdigest() != entry["blake2b"]
        ):
            raise NativeCorrupt(f"page {n} does not match its manifest")
        text = data.decode("utf-8")
        if len(text) != entry.get("chars", len(text)):
            raise NativeCorrupt(f"page {n} does not match its manifest")
        if self._texts is None:
            self._texts = {}
        self._texts[n] = text
        return text

    def verify(self) -> bool:
        """Whether every page file matches the manifest (reads and keeps them)."""
        try:
            for p in self.manifest["pages"]:
                self.page_text(p["page"])
        except NativeCorrupt:
            return False
        return True

    def regions(self, n: int) -> list[str]:
        """The layout regions of page ``n`` (empty for a page without text)."""
        text = self.page_text(n)
        if not text:
            return []
        entry = self.manifest["pages"][n - 1]
        cuts = [0, *entry.get("breaks", []), len(text)]
        return [text[a:b] for a, b in zip(cuts, cuts[1:], strict=False)]

    def chunks(self) -> list[dict[str, Any]]:
        """The layout regions of the pages that delivered text, as matcher chunks with their
        physical page number, in order. Every chunk border is a hard border for the matcher: a
        quote never spans two regions, two pages, a gap page or the cut end of a truncated page
        (that text is not in the cache)."""
        out: list[dict[str, Any]] = []
        for p in self.manifest["pages"]:
            # OCR is a reading/search aid, never automatic verbatim verification.
            if p.get("ocr") or p["gap"] not in USABLE_GAPS or not p.get("file"):
                continue
            for k, region in enumerate(self.regions(p["page"])):
                if region.strip():
                    out.append(
                        {"content": region, "positions": [[p["page"], 0, 0, 0, 0]], "region": k}
                    )
        return out


def _load_generation(path: Path, digest: str, gen: str, current: str) -> NativeText | None:
    try:
        manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("pages"), list):
        return None  # valid JSON of the wrong shape is a rejected entry, not a crash
    try:
        if (
            manifest.get("format") != FORMAT
            or manifest.get("check") != _check(manifest)
            or manifest.get("digest") != digest
            or manifest.get("generation") != gen
            or len(manifest["pages"]) != manifest["page_count"]
        ):
            return None
        for i, p in enumerate(manifest["pages"], 1):
            if p["page"] != i:
                return None
            if p.get("file") and (path / p["file"]).stat().st_size != p["bytes"]:
                return None
    except (OSError, KeyError, TypeError, AttributeError):
        return None
    return NativeText(digest, gen, gen == current, manifest, path)


def candidates(lib: Library, digest: str | None) -> list[NativeText]:
    """Entries of these bytes whose manifest passes the cheap checks, best first (the current
    build, then the newest). Their page files are verified only when read."""
    if not digest or not _DIGEST.fullmatch(digest):
        return []
    base = _digest_dir(lib, digest)
    current = generation(lib)
    try:
        names = [p.name for p in base.iterdir() if _GEN.fullmatch(p.name)]
    except OSError:
        return []
    found = [
        t for t in (_load_generation(base / n, digest, n, current) for n in names) if t is not None
    ]
    found.sort(key=lambda t: (t.current, t.manifest.get("created_at") or ""), reverse=True)
    return found


def load(lib: Library, digest: str | None) -> NativeText | None:
    """The entry to serve for these archived bytes: the best candidate whose every page file
    matches its manifest (the current generation when it is intact, else the newest intact
    entry of an earlier build), else None. Never writes."""
    for text in candidates(lib, digest):
        if text.verify():
            return text
    return None


def _job_for(lib: Library, version_id: str, gen: str) -> dict[str, Any] | None:
    job = lib.registry.find_job_by_key(job_key(version_id, gen))
    if job is not None:
        return job
    with lib.registry.read() as c:
        r = c.execute(
            "SELECT job_id FROM jobs WHERE type=? AND substr(idempotency_key,1,?)=? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (JOB_TYPE, len(f"native:{version_id}:"), f"native:{version_id}:"),
        ).fetchone()
    return lib.registry.get_job(r["job_id"]) if r else None


def status(lib: Library, version: dict[str, Any] | None, *, verify: bool = True) -> dict[str, Any]:
    """Whether native text exists for a version (``ready``), is coming (``pending``), failed
    (``failed``), was never requested (``missing``) or does not apply (``not_applicable``).
    With ``verify=False`` (a read, which checks every page it serves) ``ready`` means an entry
    passes the cheap manifest checks; its page files are not read here."""
    if not version or not version.get("digest") or version.get("media_type") != "application/pdf":
        return {"state": "not_applicable"}
    text = (
        load(lib, version["digest"])
        if verify
        else next(iter(candidates(lib, version["digest"])), None)
    )
    gen = generation(lib)
    job = _job_for(lib, version["version_id"], gen)
    out: dict[str, Any] = {"job_id": job["job_id"] if job else None}
    if job:
        out["job_state"] = job["state"]
    if text is not None:
        out.update(state="ready", **text.provenance())
        if not text.current:
            out["next_action"] = "an earlier build is served; `research-library native backfill`"
        return out
    if job is None:
        out.update(
            state="missing",
            reason="native_text_not_requested",
            next_action="`research-library native backfill` (an operator step)",
        )
    elif job["state"] == JobState.PERMANENT_FAILURE.value:
        out.update(
            state="failed",
            reason="native_extraction_failed",
            error_code=job["error_code"],
            error=job["error"],
            next_action="read the PDF pages directly; `research-library native backfill "
            "--retry-failed` retries after the cause is fixed",
        )
    elif job["state"] == JobState.SUCCEEDED.value:
        out.update(
            state="missing",
            reason="native_cache_missing",
            next_action="`research-library native backfill` (the cache was removed or rejected)",
        )
    else:
        out.update(
            state="pending", reason="native_text_not_ready", next_action="wait for the worker"
        )
    return out


# -- extraction (worker only) -----------------------------------------------------------------
_BOOT = (
    "import sys; sys.path.insert(0, sys.argv[1]); "
    "from agent_native_research_library.native_child import main; sys.exit(main(sys.argv[2:]))"
)


def child_argv(src: Path, out_dir: Path, opts: dict[str, Any]) -> list[str]:
    """The extraction command: an isolated interpreter running this package's ``native_child``."""
    pkg_parent = str(Path(__file__).resolve().parent.parent)
    return [sys.executable, "-I", "-c", _BOOT, pkg_parent, str(src), str(out_dir), json.dumps(opts)]


def _child_env() -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C.UTF-8"}


class ExtractionFailed(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _clean_staging(staging: Path, max_age_s: float) -> None:
    """Remove staging directories a killed worker left behind (never a live one: by age)."""
    now = time.time()
    with contextlib.suppress(OSError):
        for entry in staging.iterdir():
            with contextlib.suppress(OSError):
                if now - entry.stat().st_mtime > max_age_s:
                    shutil.rmtree(entry, ignore_errors=True)


def _run_child(argv: list[str], timeout_s: float) -> tuple[int, str, str]:
    proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        env=_child_env(),
        close_fds=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise ExtractionFailed("native_timeout", f"extraction exceeded {timeout_s:g}s") from None
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def extract(lib: Library, version: dict[str, Any]) -> dict[str, Any]:
    """Extract and publish the native text of one archived PDF version (idempotent).

    Raises ``ExtractionFailed`` for a failure of this document (unreadable, timeout, resource
    limit, digest mismatch); ``OSError`` for a failure of the cache filesystem."""
    digest = version["digest"]
    gen = generation(lib)
    existing = load(lib, digest)
    if existing is not None and existing.current:
        return {
            "state": "ready",
            "generation": gen,
            "reused": True,
            "pages": existing.manifest["page_count"],
        }
    src = lib.archive.artifact_path(digest, "application/pdf")
    if not src.is_file():
        raise ExtractionFailed("artifact_missing", "the archived PDF is missing")
    opts = {
        **settings(lib),
        "timeout_s": lib.cfg.native.timeout_s,
        "memory_mb": lib.cfg.native.memory_mb,
        **(
            {
                "ocr_command": [
                    str(lib.cfg.native.directml_python),
                    "-I",
                    lib.cfg.native.directml_script,
                    str(lib.cfg.native.directml_device),
                ]
            }
            if lib.cfg.native.directml_python
            else {}
        ),
    }
    staging = _root(lib) / ".staging"
    data_dir(staging, lib.cfg.home)
    _clean_staging(staging, max(600.0, 2 * lib.cfg.native.timeout_s + 60))
    work = Path(tempfile.mkdtemp(dir=staging, prefix=f"{gen}-{digest[:12]}-"))
    try:
        started = time.monotonic()
        code, out, err = _run_child(child_argv(src, work, opts), lib.cfg.native.timeout_s)
        try:
            summary = json.loads(out) if out.strip() else None
        except ValueError:
            summary = None
        if summary is None or not isinstance(summary, dict):
            sig = -code if code < 0 else None
            what = f"signal {signal.Signals(sig).name}" if sig else f"exit {code}"
            limit = sig in (signal.SIGXCPU, signal.SIGKILL) or "MemoryError" in err
            raise ExtractionFailed(
                "native_resource_limit" if limit else "native_crashed",
                f"extraction stopped ({what}) without a result: {err.strip()[-200:]}",
            )
        if not summary.get("ok"):
            kind = summary.get("error", "failed")
            if kind == "cache_io":
                raise CacheIOError(
                    f"the extraction could not write its pages: {summary.get('detail')}"
                )
            code_name = {
                "unreadable": "native_unreadable",
                "resource_limit": "native_resource_limit",
                "source_unreadable": "artifact_missing",
                "engine_unavailable": "native_engine_unavailable",
            }.get(kind, "native_failed")
            raise ExtractionFailed(code_name, f"{kind}: {summary.get('detail', '')}"[:300])
        if summary.get("digest") != digest:
            raise ExtractionFailed(
                "archive_digest_mismatch", "the archived bytes do not match the version's digest"
            )
        ident = engine_identity()
        if summary.get("engine_version") != ident["engine_version"] or not str(
            summary.get("pdfium_build", "")
        ).startswith(ident["pdfium"]):
            engine_identity.cache_clear()  # the package was replaced under a running process
            raise ExtractionFailed(
                "native_engine_mismatch", "the subprocess ran another engine build"
            )
        manifest = _manifest(
            lib, work, summary, digest, gen, ident, opts, time.monotonic() - started
        )
        # Serialize publication with relocation, just like revoke().
        with lib.registry.write():
            final = _publish(lib, work, digest, gen, manifest)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return {
        "state": "ready",
        "generation": gen,
        "reused": final is None,
        "pages": manifest["page_count"],
        "gap_pages": sum(1 for p in manifest["pages"] if p["gap"] is not None),
        "seconds": manifest["seconds"],
    }


def _manifest(
    lib: Library,
    work: Path,
    summary: dict[str, Any],
    digest: str,
    gen: str,
    ident: dict[str, str],
    opts: dict[str, Any],
    seconds: float,
) -> dict[str, Any]:
    pages = summary.get("pages")
    count = summary.get("page_count")
    if not isinstance(pages, list) or not isinstance(count, int) or len(pages) != count:
        raise ExtractionFailed("native_failed", "the extraction summary is inconsistent")
    total = 0
    out_pages = []
    for i, p in enumerate(pages, 1):
        if not isinstance(p, dict) or p.get("page") != i:
            raise ExtractionFailed("native_failed", "the extraction summary is inconsistent")
        entry: dict[str, Any] = {"page": i, "gap": p.get("gap"), "detail": p.get("detail")}
        if p.get("file"):
            chars = p.get("chars")
            breaks = p.get("breaks")
            if (
                not isinstance(chars, int)
                or not isinstance(breaks, list)
                or any(not isinstance(b, int) for b in breaks)
                or breaks != sorted(set(breaks))
                or any(not 0 < b < chars for b in breaks)
                or p.get("layout") not in ("regions", "lines")
            ):
                raise ExtractionFailed("native_failed", f"page {i} has an invalid layout record")
            name = str(p["file"])
            if name != f"p{i:05d}.txt":
                raise ExtractionFailed("native_failed", "unexpected page file name")
            data = (work / name).read_bytes()
            if len(data) != p.get("bytes"):
                raise ExtractionFailed("native_failed", f"page {i} file is incomplete")
            total += len(data)
            entry.update(
                file=name,
                bytes=len(data),
                blake2b=hashlib.blake2b(data, digest_size=16).hexdigest(),
                chars=p.get("chars"),
                word_chars=p.get("word_chars"),
                images=p.get("images"),
                breaks=p["breaks"],
                layout=p["layout"],
                **({"ocr": True} if p.get("ocr") else {}),
            )
        out_pages.append(entry)
    if total > lib.cfg.native.max_output_bytes:
        raise ExtractionFailed("native_resource_limit", "the extraction exceeded its output limit")
    extra = sorted(set(os.listdir(work)) - {p["file"] for p in out_pages if p.get("file")})
    if extra:
        raise ExtractionFailed("native_failed", f"unexpected files in the extraction: {extra[:3]}")
    manifest: dict[str, Any] = {
        "format": FORMAT,
        "digest": digest,
        "media_type": "application/pdf",
        **ident,
        "settings": {k: opts[k] for k in settings(lib)},
        "generation": gen,
        "page_count": count,
        "pages": out_pages,
        "truncated": any(p["gap"] == "truncated" for p in out_pages),
        "bytes": total,
        "seconds": round(seconds, 3),
        "created_at": utcnow(),
        # unique per publication, inside the checked body: ``check`` identifies this publication
        "publication": secrets.token_hex(16),
    }
    manifest["check"] = _check(manifest)
    return manifest


def _publish(
    lib: Library, work: Path, digest: str, gen: str, manifest: dict[str, Any]
) -> Path | None:
    """Make ``work`` the entry ``<digest>/<gen>`` with one rename. Returns the new path, or None
    when an intact entry was already there (another worker published it first)."""
    fd = os.open(work / "manifest.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        write_all(fd, json.dumps(manifest, sort_keys=True, ensure_ascii=True).encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    for entry in work.iterdir():  # published data is immutable: read-only files
        os.chmod(entry, 0o440 if shared(lib.cfg.home) else 0o400)
    if shared(lib.cfg.home):
        work.chmod(0o2770)
    _fsync_path(work)
    base = _digest_dir(lib, digest)
    data_dir(base, lib.cfg.home)
    final = base / gen
    for _ in range(2):
        try:
            os.rename(work, final)
        except OSError:
            if not final.exists():
                raise
            there = _load_generation(final, digest, gen, gen)
            if there is not None and there.verify():
                return None
            # a damaged entry under the name: keep it for inspection, never serve it
            os.rename(
                final,
                base
                / f"{gen}.corrupt-{time.strftime('%Y%m%dT%H%M%S')}-{os.getpid()}-{secrets.token_hex(4)}",
            )
            continue
        _fsync_path(base)
        return final
    raise OSError("could not publish the native text entry")


def handle_native_extract(lib: Library, job: dict[str, Any]) -> dict[str, Any]:
    """Job handler. A failure of the document is permanent (the same bytes and build fail the
    same way; ``native backfill --retry-failed`` retries it); a cache filesystem error retries.
    Afterwards, quotes waiting for this version are checked again, locally."""
    from .ingest import LeaseLost, Permanent, Retry

    version = lib.registry.get_version(job["payload"]["version_id"])
    if (
        version is None
        or not version.get("digest")
        or version.get("media_type") != "application/pdf"
    ):
        raise Permanent("no_archived_pdf", "the version has no archived PDF")
    guard = job.get("_lease")
    if guard is not None:
        guard.check()
    try:
        result = extract(lib, version)
    except ExtractionFailed as exc:
        raise Permanent(exc.code, str(exc)) from exc
    except OSError as exc:
        raise Retry("native_cache_io", f"{type(exc).__name__}: {exc}"[:200], 30.0) from exc
    if guard is not None and guard.lost:
        raise LeaseLost(job["job_id"])
    result["rechecked"] = recheck_after_publication(lib, version["digest"])  # evidence first
    from . import search_index

    # the passages of the entry served now (also after ``reused``: a crash may have come between
    # publication and indexing); optional, never fails the job
    result["search_index"] = search_index.add_native(lib, version["digest"])
    return result


def recheck_after_publication(lib: Library, digest: str) -> dict[str, int]:
    """Check again, locally (no RAGFlow), the pending and index-only negative evidence of every
    version with these bytes. Never raises: it must not fail the extraction job."""
    from . import novelty

    counts: dict[str, int] = {}
    try:
        with lib.registry.read() as c:
            vids = [
                r[0]
                for r in c.execute(
                    "SELECT version_id FROM versions WHERE digest=? AND media_type='application/pdf'",
                    (digest,),
                )
            ]
        for vid in vids:
            out = novelty.verify_pending(
                lib,
                version_id=vid,
                states=("pending", "not_found"),
                evidence_mode="local_only",
                limit=None,  # every row of the version, in batches
            )
            for k, v in out["states"].items():
                counts[k] = counts.get(k, 0) + v
    except Exception:  # noqa: BLE001
        log.warning("re-check after native publication failed", exc_info=True)
    return counts


def enqueue(
    lib: Library, version_id: str, project: str | None = None
) -> tuple[dict[str, Any], bool]:
    return lib.registry.enqueue_job(
        JOB_TYPE, job_key(version_id, generation(lib)), {"version_id": version_id}, project=project
    )


# -- operator commands ------------------------------------------------------------------------
def backfill(
    lib: Library,
    *,
    limit: int | None = None,
    retry_failed: bool = False,
    version_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Queue extraction of archived PDFs that have no entry of the current build. A job that is
    queued or held by a worker is left alone; a failed one is requeued only with
    ``retry_failed``; a succeeded one whose entry is gone is requeued. Each requeue checks the
    job's state in its own transaction (``requeue_job``)."""
    gen = generation(lib)
    sql = (
        "SELECT version_id, digest FROM versions WHERE media_type='application/pdf' "
        "AND digest IS NOT NULL"
    )
    args: list[Any] = []
    if version_ids is not None:
        sql += (
            f" AND version_id IN ({','.join('?' * len(version_ids))})" if version_ids else " AND 0"
        )
        args += version_ids
    with lib.registry.read() as c:
        rows = c.execute(sql + " ORDER BY created_at, rowid", args).fetchall()
    out: dict[str, Any] = {
        "generation": gen,
        "current": 0,
        "queued": 0,
        "requeued": 0,
        "active": 0,
        "failed_left": 0,
    }
    for r in rows:
        if limit is not None and out["queued"] + out["requeued"] >= limit:
            break
        text = load(lib, r["digest"])
        if text is not None and text.current:
            out["current"] += 1
            continue
        key = job_key(r["version_id"], gen)
        job = lib.registry.find_job_by_key(key)
        if job is None:
            _, created = lib.registry.enqueue_job(JOB_TYPE, key, {"version_id": r["version_id"]})
            out["queued" if created else "active"] += 1
        elif job["state"] in (
            JobState.QUEUED.value,
            JobState.RETRY_WAIT.value,
            JobState.LEASED.value,
        ):
            out["active"] += 1
        elif job["state"] == JobState.PERMANENT_FAILURE.value:
            if retry_failed and lib.registry.requeue_job(job["job_id"]):
                out["requeued"] += 1
            else:
                out["failed_left"] += 1
        elif lib.registry.requeue_job(job["job_id"], states=(JobState.SUCCEEDED.value,)):
            out["requeued"] += 1  # it succeeded, but its entry is gone or was rejected
        else:
            out["active"] += 1
    return out


def revoke(lib: Library, digest: str) -> dict[str, Any]:
    """Stop serving every entry of these bytes (renamed aside, kept for inspection). Stored
    evidence is not touched; checks that need the text are pending until a backfill runs."""
    if not _DIGEST.fullmatch(digest or ""):
        raise LibraryError("invalid_argument", "digest must be a BLAKE2b-256 hex digest")
    base = _digest_dir(lib, digest)
    moved = []
    withdrawn: list[str] = []  # the publications taken out of service
    # under the registry's write lock: a save that cleared a quote with one of these entries
    # validates, in its own write transaction, that the entry is still served (``served``), so a
    # withdrawal either precedes that validation (the save is refused) or follows the commit
    with lib.registry.write(), contextlib.suppress(FileNotFoundError):
        for entry in base.iterdir():
            if _GEN.fullmatch(entry.name):
                with contextlib.suppress(OSError, ValueError, AttributeError):
                    check = json.loads((entry / "manifest.json").read_text()).get("check")
                    if isinstance(check, str):
                        withdrawn.append(check)
                # unique: a second withdrawal in the same second must not collide with the first
                stamp = f"{time.strftime('%Y%m%dT%H%M%S')}-{secrets.token_hex(4)}"
                os.rename(entry, base / f"{entry.name}.revoked-{stamp}")
                moved.append(entry.name)
        if moved:
            _fsync_path(base)
    from . import search_index

    # outside the registry lock; only rows of the withdrawn publications (a later publication's
    # rows stay); a failure is harmless: queries drop rows of publications no longer served
    removed = search_index.forget_native(lib, digest, withdrawn)
    return {"digest": digest, "revoked": moved, "search_rows_removed": removed}


def publication(text: NativeText) -> str:
    """The identity of one publication of an entry: its manifest's ``check``. A manifest of this
    build carries a random ``publication`` token inside the checked body, so a republication of
    the same bytes and build (even within the same second) has another identity; two legacy
    manifests share it only when every page file hashes identically."""
    return str(text.manifest["check"])


def winner(lib: Library, digest: str | None) -> NativeText | None:
    """The entry a one-page native read serves for a page that passes its hash check: the best
    candidate (the current build, else the newest). Page files are not verified here."""
    found = candidates(lib, digest)
    return found[0] if found else None


def served(lib: Library, digest: str, gen: str, publication: str | None) -> bool:
    """Whether the publication a check used is still the one served at ``<digest>/<gen>``: not
    revoked, not replaced by a republication, and a manifest whose body matches its ``check``.
    Reads one manifest."""
    if not publication or not _DIGEST.fullmatch(digest or "") or not _GEN.fullmatch(gen or ""):
        return False
    try:
        manifest = json.loads((_digest_dir(lib, digest) / gen / "manifest.json").read_text())
    except (OSError, ValueError):
        return False
    return (
        isinstance(manifest, dict)
        and manifest.get("check") == publication
        and _check(manifest) == publication
    )


__all__ = [
    "JOB_TYPE",
    "NativeCorrupt",
    "NativeText",
    "backfill",
    "enqueue",
    "extract",
    "generation",
    "handle_native_extract",
    "load",
    "publication",
    "recheck_after_publication",
    "revoke",
    "served",
    "status",
    "winner",
]
