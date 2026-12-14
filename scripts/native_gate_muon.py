"""Gate A live validation: native PDF text of the pinned Muon PDFs against an independent engine.

Copies the archived PDFs of a source library home (read-only; nothing there is written) into a
temporary library, extracts their native text through the worker exactly as production would,
then samples, with a fixed seed, sentences from the page-marked PyMuPDF text of each PDF
(``pages/<arxiv-id>.txt`` in the run directory: ``=== PDF PAGE n ===`` markers) and checks each
with the library's quote matcher against the native text of the same version. Reports matches,
page agreement for unambiguous single-page matches, and every miss with its page, for inspection
of the rendered original (``--render`` writes PNGs of the pages of misses and a sample of
positives).

    uv run python scripts/native_gate_muon.py --run-dir ~/.local/share/muon-live-7HkuY4g1 \
        --out /path/to/report.json [--per-pdf 12] [--seed 20261214] [--render DIR]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_native_research_library import native_text, quotes, service  # noqa: E402
from agent_native_research_library.config import Config  # noqa: E402
from agent_native_research_library.library import Library  # noqa: E402
from agent_native_research_library.worker import Worker  # noqa: E402

PAGE = re.compile(r"^=== PDF PAGE (\d+) ===$", re.M)
MIN_SAMPLES = 10  # the gate needs at least this many eligible sentences per PDF
SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")


def source_versions(run_dir: Path) -> list[dict[str, Any]]:
    reg = run_dir / "library" / "registry.sqlite3"
    c = sqlite3.connect(f"file:{reg}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    try:
        rows = c.execute(
            "SELECT v.version_id, v.version_label, v.digest, i.value AS arxiv FROM versions v "
            "JOIN identifiers i ON i.paper_id=v.paper_id AND i.namespace='arxiv' "
            "WHERE v.media_type='application/pdf' AND v.digest IS NOT NULL ORDER BY i.value"
        ).fetchall()
    finally:
        c.close()
    out = []
    for r in rows:
        pdf = run_dir / "library" / "archive" / "blake2b" / r["digest"][:2] / f"{r['digest']}.pdf"
        name = f"{r['arxiv']}{r['version_label']}"
        pages = run_dir / "pages" / f"{name}.txt"
        missing = [str(x) for x in (pdf, pages) if not x.is_file()]
        out.append({**dict(r), "name": name, "pdf": pdf, "pages": pages, "missing": missing})
    return out  # every archived PDF of the registry: the gate's expected inventory


def pymupdf_pages(path: Path) -> dict[int, str]:
    text = path.read_text(encoding="utf-8")
    marks = list(PAGE.finditer(text))
    return {
        int(m.group(1)): text[m.end() : marks[i + 1].start() if i + 1 < len(marks) else len(text)]
        for i, m in enumerate(marks)
    }


def eligible(page_text: str) -> list[str]:
    """Prose sentences of one page: at least 8 words and 15 normalised characters, mostly
    letters (formulas, tables and references are left out), kept with their line breaks."""
    out = []
    for raw in SENTENCE_END.split(page_text):
        s = raw.strip()
        flat = " ".join(s.split())
        words = flat.split()
        letters = sum(ch.isalpha() for ch in flat)
        if (
            len(words) >= 8
            and len(flat) <= 400
            and letters >= 0.75 * len(flat.replace(" ", ""))
            and not re.search(r"\[\d|arXiv|https?://|et al\.,", flat)
        ):
            out.append(s)
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--per-pdf", type=int, default=12)
    ap.add_argument("--seed", type=int, default=20261214)
    ap.add_argument("--render", type=Path)
    args = ap.parse_args(argv)
    run_dir = args.run_dir.expanduser()
    versions = source_versions(run_dir)
    work = Path(tempfile.mkdtemp(prefix="native-gate-"))
    try:
        inbox = work / "inbox"
        inbox.mkdir()
        cfg = Config.model_validate(
            {"library": {"home": str(work / "home"), "import_dirs": [str(inbox)]}}
        )
        lib = Library(cfg)
        rng = random.Random(args.seed)  # noqa: S311 - a reproducible sentence sample
        render_rng = random.Random(args.seed + 1)  # noqa: S311 - never draws from the sample
        report: dict[str, Any] = {
            "seed": args.seed,
            "engine": native_text.engine_identity(),
            "host": {
                "machine": platform.machine(),
                "cpu": _cpu(),
                "python": platform.python_version(),
                "storage": _fs(work),
                "cache": "warm (PDFs copied just before extraction)",
            },
            "pdfs": [],
        }
        for v in versions:
            if v["missing"]:
                report["pdfs"].append(
                    {"pdf": v["name"], "error": "input_missing", "missing": v["missing"]}
                )
                continue
            shutil.copyfile(
                v["pdf"], inbox / f"{v['name']}.pdf"
            )  # a copy: the source stays read-only
            imp = service.import_pdf(lib, str(inbox / f"{v['name']}.pdf"), project="native-gate")
            assert imp["digest"] == v["digest"], "copied bytes differ from the archive"
            started = time.monotonic()
            Worker(lib, types=["native_extract"]).run_once([imp["native_job_id"]])
            seconds = time.monotonic() - started
            text = native_text.load(lib, v["digest"])
            if text is None:
                job = lib.registry.get_job(imp["native_job_id"])
                report["pdfs"].append({"pdf": v["name"], "error": job["error_code"]})
                continue
            ref = pymupdf_pages(v["pages"])
            pool = [(p, s) for p, body in sorted(ref.items()) for s in eligible(body)]
            sample = rng.sample(pool, min(args.per_pdf, len(pool)))
            cache = quotes.IndexCache(lib, mode="local_only")  # the production check, offline
            results = []
            for page, sentence in sample:
                state, detail = quotes.check_in_version(cache, imp["version_id"], sentence, page)
                found = detail.get("pages_found") or []
                flat = " ".join(sentence.split())
                results.append(
                    {
                        "page": page,
                        "state": state,
                        "pages_found": found,
                        "page_agrees": (found == [page]) if len(found) == 1 else None,
                        # the report keeps no source text for positives (rerun with the seed to
                        # see them) and a prefix of each miss for cause analysis
                        **(
                            {"sentence_blake2b64": _h64(flat)}
                            if state == "verified"
                            else {"sentence": flat[:160], "reason": detail.get("reason")}
                        ),
                    }
                )
            matched = [r for r in results if r["state"] == "verified"]
            single = [r for r in matched if r["page_agrees"] is not None]
            report["pdfs"].append(
                {
                    "pdf": v["name"],
                    "digest": v["digest"],
                    "pages": text.manifest["page_count"],
                    "gap_pages": [p["page"] for p in text.pages if p["gap"]],
                    "extraction_seconds_in_worker": round(seconds, 3),
                    "eligible_sentences": len(pool),
                    "sampled": len(results),
                    "matched": len(matched),
                    "match_rate": round(len(matched) / len(results), 3) if results else None,
                    "single_page_matches": len(single),
                    "page_agreement": (
                        round(sum(r["page_agrees"] for r in single) / len(single), 3)
                        if single
                        else None
                    ),
                    "misses": [r for r in results if r["state"] != "verified"],
                    "results": results,
                }
            )
            if args.render:
                _render(args.render, v, text, results, render_rng)
        done = [p for p in report["pdfs"] if p.get("sampled", 0) >= MIN_SAMPLES]
        total = sum(p["sampled"] for p in done)
        hits = sum(p["matched"] for p in done)
        single = sum(p["single_page_matches"] for p in done)
        agree = sum(sum(1 for r in p["results"] if r["page_agrees"]) for p in done)
        report["overall"] = {
            # every pinned PDF must have been extracted and sampled, or the gate is incomplete
            "complete": len(done) == len(versions) and bool(versions),
            "expected_pdfs": len(versions),
            "pdfs_missing": [p["pdf"] for p in report["pdfs"] if p.get("sampled", 0) < MIN_SAMPLES],
            "sampled": total,
            "matched": hits,
            "match_rate": round(hits / total, 3) if total else None,
            "min_pdf_match_rate": min(
                (p["match_rate"] for p in done if p["match_rate"] is not None), default=None
            ),
            "page_agreement": round(agree / single, 3) if single else None,
        }
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=1, ensure_ascii=False))
        print(json.dumps({"overall": report["overall"], "per_pdf": [
            {k: p.get(k) for k in ("pdf", "pages", "sampled", "matched", "match_rate", "page_agreement")}
            for p in report["pdfs"]
        ]}, indent=1))  # fmt: skip
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


def _render(
    out: Path, v: dict[str, Any], text: Any, results: list[dict[str, Any]], rng: random.Random
) -> None:
    import pypdfium2 as pdfium

    out.mkdir(parents=True, exist_ok=True)
    pages = {r["page"] for r in results if r["state"] != "verified"}
    positives = [r for r in results if r["state"] == "verified"]
    if positives:
        pages.add(rng.choice(positives)["page"])
    pdf = pdfium.PdfDocument(str(v["pdf"]))
    try:
        for n in sorted(pages):
            img = pdf[n - 1].render(scale=1.6).to_pil()
            img.save(out / f"{v['name']}-p{n}.png")
    finally:
        pdf.close()


def _h64(text: str) -> str:
    return hashlib.blake2b(text.encode(), digest_size=8).hexdigest()


def _cpu() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor()


def _fs(path: Path) -> str:
    try:
        out = (
            subprocess.run(  # noqa: S603
                ["/usr/bin/df", "-T", str(path)], capture_output=True, text=True, check=True
            )
            .stdout.splitlines()[-1]
            .split()
        )
        return f"{out[1]} ({out[0]})"
    except (OSError, subprocess.CalledProcessError, IndexError):
        return "unknown"


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
