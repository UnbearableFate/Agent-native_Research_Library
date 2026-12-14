"""Muon spot check of native search: rare-term queries find their page in native text alone.

Copies the archived PDFs of a source library home (read-only; nothing there is written) into a
temporary library, extracts their native text through the worker, then samples sentences with a
fixed seed from the page-marked PyMuPDF text of each PDF (an independent engine; see
``native_gate_muon.py``). Each query is the sentence's rarest words (page document frequency over
all PDFs). A query passes when a local-only search (no RAGFlow, no embedding service) returns
the same version and page among its native hits. This is a spot check of retrieval, not a
measurement of a survey workflow.

    uv run python scripts/native_search_spot_muon.py --run-dir ~/.local/share/muon-live-7HkuY4g1 \
        --out /path/to/report.json [--per-pdf 12] [--terms 4] [--seed 20261214]
"""

from __future__ import annotations

import argparse
import json
import random
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from native_gate_muon import eligible, pymupdf_pages, source_versions  # noqa: E402

from agent_native_research_library import native_search, retrieval, service  # noqa: E402
from agent_native_research_library.config import Config  # noqa: E402
from agent_native_research_library.library import Library  # noqa: E402
from agent_native_research_library.worker import Worker  # noqa: E402

WORD = re.compile(r"[a-z]{4,}")


def words(text: str) -> set[str]:
    return set(WORD.findall(text.lower()))


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--per-pdf", type=int, default=12)
    ap.add_argument("--terms", type=int, default=4)
    ap.add_argument("--seed", type=int, default=20261214)
    args = ap.parse_args(argv)
    versions = [v for v in source_versions(args.run_dir.expanduser()) if not v["missing"]]
    work = Path(tempfile.mkdtemp(prefix="native-spot-"))
    try:
        inbox = work / "inbox"
        inbox.mkdir()
        cfg = Config.model_validate(
            {"library": {"home": str(work / "home"), "import_dirs": [str(inbox)]}}
        )
        lib = Library(cfg)
        ids: dict[str, str] = {}
        for v in versions:
            shutil.copyfile(v["pdf"], inbox / f"{v['name']}.pdf")  # the source stays read-only
            imp = service.import_pdf(lib, str(inbox / f"{v['name']}.pdf"), project="native-spot")
            assert imp["digest"] == v["digest"], "copied bytes differ from the archive"
            Worker(lib, types=["native_extract"]).run_once([imp["native_job_id"]])
            ids[v["name"]] = imp["version_id"]
        refs = {v["name"]: pymupdf_pages(v["pages"]) for v in versions}
        df: Counter[str] = Counter()
        for pages in refs.values():
            for body in pages.values():
                df.update(words(body))
        rng = random.Random(args.seed)  # noqa: S311 - a reproducible sentence sample
        report: dict[str, Any] = {
            "seed": args.seed,
            "terms_per_query": args.terms,
            "pdfs": [],
            "entries": {v["name"]: native_search.entry_state(lib, v["digest"]) for v in versions},
        }
        for v in versions:
            pool = [(p, s) for p, body in sorted(refs[v["name"]].items()) for s in eligible(body)]
            results = []
            for page, sentence in rng.sample(pool, min(args.per_pdf, len(pool))):
                terms = sorted(words(sentence), key=lambda w: (df[w], -len(w), w))[: args.terms]
                t0 = time.monotonic()
                env = retrieval.search_local(lib, " ".join(terms), local_only=True, top_k=10)
                seconds = time.monotonic() - t0
                native = [h for h in env["results"] if h.get("text_source") == "native"]
                rank = next(
                    (
                        i
                        for i, h in enumerate(native, 1)
                        if h["version_id"] == ids[v["name"]] and h["page"] == page
                    ),
                    None,
                )
                results.append(
                    {
                        "page": page,
                        "query": " ".join(terms),
                        "rank": rank,
                        "same_version_pages": sorted(
                            {h["page"] for h in native if h["version_id"] == ids[v["name"]]}
                        ),
                        "leg": env["legs"]["native"]["status"],
                        "seconds": round(seconds, 4),
                    }
                )
            found = [r for r in results if r["rank"] is not None]
            report["pdfs"].append(
                {
                    "pdf": v["name"],
                    "sampled": len(results),
                    "found_in_top_10": len(found),
                    "rank_1": sum(1 for r in found if r["rank"] == 1),
                    "results": results,
                }
            )
        sampled = sum(p["sampled"] for p in report["pdfs"])
        found = sum(p["found_in_top_10"] for p in report["pdfs"])
        times = sorted(r["seconds"] for p in report["pdfs"] for r in p["results"])
        report["overall"] = {
            "pdfs": len(versions),
            "sampled": sampled,
            "found_in_top_10": found,
            "rank_1": sum(p["rank_1"] for p in report["pdfs"]),
            "found_rate": round(found / sampled, 3) if sampled else None,
            "query_seconds_p95": times[max(0, int(0.95 * len(times)) - 1)] if times else None,
        }
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=1, ensure_ascii=False))
        print(json.dumps(report["overall"], indent=1))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
