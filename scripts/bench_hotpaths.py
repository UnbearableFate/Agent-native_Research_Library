#!/usr/bin/env python3
"""Time the hot paths of the library on a synthetic one: search, intake, indexing, the
acquisition ledger and MCP calls, through the real HTTP clients against a local stub of RAGFlow
and the embedding service.

    uv run python scripts/bench_hotpaths.py seed DIR           # once, about a minute
    uv run python scripts/bench_hotpaths.py run DIR OUT.json   # about a minute

``seed`` builds the libraries that ``run`` copies, so nothing accumulates between runs. To compare
two releases, give both the same DIR and put the other source tree first on ``PYTHONPATH``;
alternate them. The stub answers at once: what is timed is this project's code, SQLite, the disk
and the HTTP client, never a model or a parser. Every scenario counts its work and its errors, and
runs in a process of its own, whose peak memory is reported.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import random
import resource
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import numpy as np
import yaml

PAPERS, DOCS, CHUNKS = 6500, 1200, 20  # papers, indexed PDFs among them, chunks of each
NATIVE, WORKS, INTAKE = 200, 1000, 60  # PDFs of the library without RAGFlow, works, submissions
WORDS = [f"{a}{b}{c}" for a in "bcdfglmnprst" for b in "aeiou" for c in "bdklmnrstvxz"]
VOCABULARY = [a + b for a in WORDS[:120] for b in WORDS[::5]]  # 17280 words


# -- text and the stub services ------------------------------------------------------------------
COMMON = 40  # the words that a query leaves out, as it does stopwords
FREQUENCY = 1 / (np.arange(len(VOCABULARY)) + 2.7)  # as in English (Zipf-Mandelbrot)
FREQUENCY /= FREQUENCY.sum()


def text(seed: int, words: int) -> str:
    """Words with a natural frequency, the same for the same seed."""
    ranks = np.random.default_rng(seed).choice(len(VOCABULARY), words, p=FREQUENCY)
    return " ".join(VOCABULARY[r] for r in ranks)


def question(seed: int) -> str:
    """The rarer words of the title of paper ``seed``."""
    return " ".join(w for w in text(seed, 9).split() if w not in VOCABULARY[:COMMON])


def vector(value: str) -> np.ndarray:
    v = np.zeros(1024, dtype=np.float32)
    for word in value.lower().split():
        v[hash_of(word) % 1024] += 1
    return v / (np.linalg.norm(v) or 1)


def hash_of(word: str) -> int:
    return int.from_bytes(word.encode()[-8:].rjust(8, b"\0")) * 2654435761 >> 7


class Stub(BaseHTTPRequestHandler):
    """The endpoints of RAGFlow v1.1.0 and of the embedding service that the library calls."""

    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True
    lock = threading.Lock()
    datasets: dict[str, dict[str, Any]] = {}
    documents: dict[str, dict[str, Any]] = {}

    def log_message(self, *_: Any) -> None:
        pass

    def reply(self, value: Any) -> None:
        body = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def chunks(self, doc: str) -> list[dict[str, Any]]:
        seed = hash_of(doc) % 2**32
        return [
            {
                "id": f"{doc}-{k}",
                "document_id": doc,
                "content": text(seed + k, 130),
                "positions": [[k // 4 + 1, 0, 0, k, 0]],
                "vector_similarity": 0.5,
            }
            for k in range(CHUNKS)
        ]

    def handle_request(self) -> None:
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        parts = url.path.removeprefix("/api/v1/").strip("/").split("/")
        if url.path == "/healthz":
            from agent_native_research_library.config import EmbeddingServiceConfig

            pinned = EmbeddingServiceConfig()
            runtime = {k: getattr(pinned, k) for k in ("model_id", "revision", "dimension")}
            return self.reply({"status": "ok", "fingerprint_id": "bench", "fingerprint": runtime})
        if url.path == "/internal/encode":
            vectors = [vector(t).tolist() for t in json.loads(body)["texts"]]
            return self.reply({"vectors": vectors, "fingerprint_id": "bench"})
        with self.lock:
            self.reply({"code": 0, "data": self.ragflow(parts, query, body)})

    def ragflow(self, parts: list[str], query: dict[str, str], body: bytes) -> Any:
        if parts == ["retrieval"]:
            asked = json.loads(body)
            docs = asked.get("document_ids") or list(self.documents)
            pick = random.Random(asked["question"])  # noqa: S311 - reproducible, not a secret
            found = [pick.choice(self.chunks(pick.choice(docs))) for _ in range(asked["page_size"])]
            return {"chunks": found}
        if parts == ["datasets"]:
            if self.command == "POST":
                name = json.loads(body)["name"]
                return self.datasets.setdefault(name, json.loads(body) | {"id": "bench-" + name})
            return [d for d in self.datasets.values() if query.get("id") in (None, d["id"])]
        if len(parts) == 2:  # the settings of a dataset
            dataset = next(d for d in self.datasets.values() if d["id"] == parts[1])
            return dataset.update(json.loads(body))
        if len(parts) == 5:  # the chunks of a document
            first = (int(query["page"]) - 1) * int(query["page_size"])
            page = self.chunks(parts[3])[first : first + int(query["page_size"])]
            return {"chunks": page, "total": CHUNKS}
        if parts[2] == "chunks":
            for doc in json.loads(body)["document_ids"]:
                self.documents[doc]["ingestion_status"] = "COMPLETED"
            return None
        if self.command == "POST":
            name = body.split(b'filename="', 1)[1].split(b'"', 1)[0].decode()
            doc = {"id": "r" + name[:-4], "name": name, "ingestion_status": "UNSTART"}
            self.documents[doc["id"]] = doc | {"chunk_count": CHUNKS, "progress": 1}
            return [self.documents[doc["id"]]]
        if len(parts) == 4:  # the metadata of a document
            return None
        key = "id" if "id" in query else "name"
        return {"docs": [d for d in self.documents.values() if d[key] == query.get(key)]}

    do_GET = do_POST = do_PUT = do_PATCH = handle_request  # noqa: N815 - names of the base class


def serve(home: Path) -> None:
    known = home / "stub.json"
    if known.is_file():
        Stub.datasets, Stub.documents = json.loads(known.read_text())
    server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    print(server.server_port, flush=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    sys.stdin.read()  # until the parent closes it
    known.write_text(json.dumps([Stub.datasets, Stub.documents]))


# -- libraries -----------------------------------------------------------------------------------
@contextmanager
def library(root: Path, *, ragflow: bool = True) -> Iterator[Any]:
    """The library below ``root``, its settings, and a stub beside it."""
    from agent_native_research_library.config import load_config
    from agent_native_research_library.library import Library

    stub = subprocess.Popen(  # noqa: S603 - this script
        [sys.executable, __file__, "serve", str(root)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert stub.stdin and stub.stdout
    url = f"http://127.0.0.1:{int(stub.stdout.readline())}"
    home = root / "library"
    settings = {
        "library": {"home": str(home), "import_dirs": [str(root)], "journal_mode": "auto"},
        "ragflow": {"enabled": ragflow, "base_url": url, "poll_interval_s": 0},
        "embedding": {"base_url": url},
    }
    personal = {
        "agents": {"scout": {"max_parallel": 1}},
        "research": {
            "providers": ["arxiv"],
            "token_budget": 10**9,
            "workflows": {"deep-research": {"min_papers": 100}},
        },
    }
    for name, value in (("config.yaml", settings), ("user.yaml", personal)):
        (root / name).write_text(yaml.safe_dump(value))
        (root / name).chmod(0o600)
    os.environ.update(
        RESEARCH_LIBRARY_CONFIG=str(root / "config.yaml"),
        RESEARCH_LIBRARY_PERSONAL=str(root / "user.yaml"),
        RESEARCH_LIBRARY_SECRETS=str(root / "none"),
        RAGFLOW_API_KEY="bench",
    )
    try:
        yield Library(load_config())
    finally:
        stub.stdin.close()
        stub.wait()


def pdf(seed: int) -> bytes:
    from reportlab.pdfgen.canvas import Canvas

    out = io.BytesIO()
    canvas = Canvas(out, invariant=True)
    for page in range(4):
        words = text(seed * 10 + page, 400).split()
        for line in range(40):
            canvas.drawString(50, 780 - 18 * line, " ".join(words[line * 10 : line * 10 + 10]))
        canvas.showPage()
    canvas.save()
    return out.getvalue()


def manifest(root: Path, first: int, count: int) -> list[dict[str, Any]]:
    """Survey items, each a PDF of its own."""
    items = []
    for n in range(first, first + count):
        path = root / f"{n}.pdf"
        path.write_bytes(pdf(n))
        items.append(
            {
                "item_id": f"p{n}",
                "source_kind": "paper",
                "media_type": "application/pdf",
                "source_url": f"https://arxiv.org/abs/2301.{n:05d}v1",
                "identifiers": [f"arxiv:2301.{n:05d}v1"],
                "title": text(n, 9),
                "abstract": text(n + 10**6, 150),
                "authors": ["Ada Lovelace"],
                "path": str(path),
            }
        )
    return items


def drain(lib: Any, types: list[str]) -> int:
    from agent_native_research_library.worker import Worker

    worker = Worker(lib, types=types)
    while worker.run_once():
        pass
    return worker.finished


def seed_local(root: Path) -> None:
    """A library without RAGFlow: archived PDFs and their native text."""
    from agent_native_research_library import search_index, survey_intake

    with library(root, ragflow=False) as lib:
        survey_intake.submit_survey(lib, "seed", "bench", manifest(root, 0, NATIVE))
        drain(lib, ["survey_import", "native_extract"])
        search_index.sync(lib)


def seed_full(root: Path) -> None:
    """A library at the size of the real one, with documents that RAGFlow holds."""
    from agent_native_research_library import search_index
    from agent_native_research_library.registry import new_id
    from agent_native_research_library.schemas import utcnow

    with library(root) as lib:
        dataset = lib.ensure_dataset(lib.cfg.ragflow.primary_dataset)
        now = utcnow()
        documents = {}
        with lib.registry.write() as c:
            for n in range(PAPERS):
                pid, vid = f"{n:032x}", new_id()
                c.execute(
                    "INSERT INTO papers (paper_id,title,abstract,authors_json,year,created_at,"
                    "updated_at,source_kind) VALUES (?,?,?,?,2024,?,?,'paper')",
                    (pid, text(n, 9), text(n + 10**6, 150), '["Ada Lovelace"]', now, now),
                )
                c.execute(
                    "INSERT INTO identifiers (paper_id,namespace,value,provenance,created_at) "
                    "VALUES (?,'arxiv',?,'bench',?)",
                    (pid, f"2401.{n:05d}", now),
                )
                if n >= DOCS:
                    continue
                c.execute(
                    "INSERT INTO versions (version_id,paper_id,source,version_label,state,"
                    "access_state,digest,path,size_bytes,media_type,created_at,updated_at) VALUES "
                    "(?,?,'arxiv','v1','indexed','fulltext_available',?,'x',9,'application/pdf',?,?)",
                    (vid, pid, f"{n:064x}", now, now),
                )
                c.execute(
                    "INSERT INTO index_documents (version_id,dataset_name,fingerprint_id,"
                    "ragflow_doc_id,doc_filename,state,chunk_count,updated_at) "
                    "VALUES (?,?,?,?,?,'indexed',?,?)",
                    (vid, dataset["name"], dataset["fingerprint_id"], f"d{n}", f"{vid}.pdf")
                    + (CHUNKS, now),
                )
                documents[f"d{n}"] = {"id": f"d{n}", "name": f"{vid}.pdf", "chunk_count": CHUNKS}
        print(search_index.sync(lib))
    known = root / "stub.json"
    datasets, _ = json.loads(known.read_text())
    known.write_text(json.dumps([datasets, documents]))


def seed(root: Path) -> None:
    makers = {"local": seed_local, "full": seed_full}
    for name in makers:
        (root / name).mkdir(parents=True)
    with ProcessPoolExecutor(2) as pool:
        for done in [pool.submit(make, root / name) for name, make in makers.items()]:
            done.result()


# -- scenarios -----------------------------------------------------------------------------------
Samples = dict[str, list[float]]  # milliseconds of each operation, by scenario


def timed(out: Samples, name: str, call: Callable[[], Any], *, per: int = 1) -> Any:
    start = time.perf_counter()
    value = call()
    out.setdefault(name, []).append((time.perf_counter() - start) * 1000 / per)
    return value


def search(lib: Any, root: Path) -> Samples:
    from agent_native_research_library import service
    from agent_native_research_library.retrieval import read_paper, search_local

    out: Samples = {}
    asked = [f"how does {question(n)}" for n in range(0, DOCS, DOCS // 40)]
    for warm in (True, False):
        times: Samples = {}
        for n, query in enumerate(asked[:3] if warm else asked):
            for level in ("paper", "passage"):
                found = timed(
                    times, f"search {level}", partial(search_local, lib, query, level=level)
                )
                assert len(found["results"]) == 10 and found["note"] is None, found["note"]
            found = timed(
                times,
                "search local",
                partial(search_local, lib, query, level="paper", local_only=True),
            )
            pid = f"{n * (DOCS // 40):032x}"
            assert pid in {r["paper_id"] for r in found["results"]}
            assert timed(times, "get_paper", partial(service.get_paper, lib, pid))["versions"]
            text_read = timed(times, "read_paper", partial(read_paper, lib, pid, max_chars=4000))
            assert len(text_read["text"]) == 4000
        out = times
    return out


def intake(lib: Any, root: Path) -> Samples:
    from agent_native_research_library.survey_intake import get_survey_status, submit_survey

    out: Samples = {}
    items = manifest(root, 10000, INTAKE)
    for name in ("submit item", "submit item again"):
        done = timed(out, name, lambda: submit_survey(lib, "s", "bench", items), per=INTAKE)
        assert [i["status"] for i in done["items"]] == ["accepted"] * INTAKE, done
    for name, kind in (
        ("import job", "survey_import"),
        ("native job", "native_extract"),
        ("index job", "index"),
    ):
        assert timed(out, name, partial(drain, lib, [kind]), per=INTAKE) == INTAKE
    states = timed(out, "survey status", lambda: get_survey_status(lib, "s"))["items"]
    assert {(i["index_state"], i["native_state"]) for i in states} == {("succeeded", "succeeded")}
    return out


def _agent(config: str, root: str, number: int, count: int) -> int:
    from agent_native_research_library.config import load_config
    from agent_native_research_library.library import Library
    from agent_native_research_library.survey_intake import submit_survey

    lib = Library(load_config(Path(config)))
    accepted = 0
    for item in manifest(Path(root), 20000 + number * count, count):
        [receipt] = submit_survey(lib, f"a{number}-{item['item_id']}", "bench", [item])["items"]
        accepted += receipt["status"] == "accepted"
    return accepted


def agents(lib: Any, root: Path) -> Samples:
    """Eight processes that submit one item after the other, while a worker imports them."""
    from agent_native_research_library.worker import Worker

    out: Samples = {}
    count, stop = 8 * 10, threading.Event()
    worker = Worker(lib, types=["survey_import"])

    def work() -> None:
        while worker.finished < count and not stop.is_set():
            worker.run_once() or time.sleep(0.005)

    def together() -> int:
        thread = threading.Thread(target=work)
        thread.start()
        try:
            arguments = zip(
                *[(str(lib.cfg.config_file), str(root), n, 10) for n in range(8)], strict=True
            )
            return sum(pool.map(_agent, *arguments))
        except BaseException:
            stop.set()
            raise
        finally:
            thread.join()

    with ProcessPoolExecutor(8) as pool:
        list(pool.map(manifest, [root] * 8, range(30000, 30800, 100), [1] * 8))  # start them
        assert timed(out, "8 agents, item to import", together, per=count) == count
    return out


def idle(lib: Any, root: Path) -> Samples:
    from agent_native_research_library import search_index

    out: Samples = {}
    for _ in range(5):
        report = timed(out, "idle sync", lambda: search_index.sync(lib, limit=64))
        assert not search_index.failed(report) and not search_index.pending(report), report
        assert not any(v["updated"] for v in report.values()), report
    return out


def ledger(lib: Any, root: Path) -> Samples:
    from agent_native_research_library.acquisition import api, supervisor
    from agent_native_research_library.acquisition import ledger as store

    lib.cfg.library.import_dirs = [root / "library/acquisition-v2/staging"]
    settings = yaml.safe_load((root / "config.yaml").read_text())
    settings["library"]["import_dirs"] = [str(d) for d in lib.cfg.library.import_dirs]
    (root / "config.yaml").write_text(yaml.safe_dump(settings))
    out: Samples = {}
    store.install(lib, lib.registry.library_id())
    scope = store.Scope(
        workflow="deep-research", question="bench", cutoff="2026-01-01", providers=["arxiv"]
    )
    run = supervisor.enroll(lib, scope, []).run

    def apply(name: str, **command: Any) -> Any:
        return timed(out, name, lambda: api.apply(lib, run, api.commands.validate_python(command)))

    for _ in range(3):
        assert len(apply("local exact", op="local", query=text(0, 1), mode="exact")["results"])
    for first in range(0, WORKS, 100):
        works = [f"arxiv:2401.{n:05d}v1" for n in range(PAPERS - first - 100, PAPERS - first)]
        group = {"basis": "judgment", "reason": "bench", "items": works}
        assert apply("screen 100", op="screen", groups=[group])["registered"] == 100
    with store.transaction(lib) as c:  # half are delivered, half only as metadata
        c.execute("UPDATE works SET state='reused',intake='not_needed' WHERE rowid%2")
        c.execute(
            "UPDATE works SET state='unavailable',error='no_route',metadata=json_set(metadata,"
            "'$.facts',json_object('source','bench','title','A title')) WHERE state='pending'"
        )
        c.execute(
            "INSERT INTO events(run,kind,payload) SELECT run,'metadata_accepted',json_object("
            "'key',id,'job','x','submission',id) FROM works WHERE state='unavailable'"
        )
    for _ in range(5):
        assert apply("progress", op="progress")["registered"] == WORKS
        assert apply("details 100", op="details", limit=100)["items"]
        assert timed(out, "host: find work", lambda: supervisor.pending(lib)) == []
        bridge = timed(out, "host: attach", lambda: supervisor.attach(lib, run)[0])
        assert not timed(out, "host: tick", bridge.tick)["errors"]
    return out


def mcp(lib: Any, root: Path) -> Samples:
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport

    out: Samples = {}

    async def session() -> None:
        code = "from agent_native_research_library.mcp_server import main; main()"
        server = StdioTransport(sys.executable, ["-c", code], env=dict(os.environ))
        start = time.perf_counter()
        async with Client(server) as client:
            assert len(await client.list_tools()) >= 30
            out["mcp start"] = [(time.perf_counter() - start) * 1000]
            for n in range(23):
                for name, tool, arguments in (
                    ("mcp get_paper", "get_paper", {"id_or_alias": f"arxiv:2401.{n:05d}"}),
                    ("mcp search", "search_local", {"query": question(n), "level": "paper"}),
                ):
                    start = time.perf_counter()
                    assert not (await client.call_tool(tool, arguments)).is_error
                    if n >= 3:  # after the first ones, which open connections
                        out.setdefault(name, []).append((time.perf_counter() - start) * 1000)

    asyncio.run(session())
    return out


SCENARIOS: dict[str, tuple[str, Callable[[Any, Path], Samples]]] = {
    "search": ("full", search),
    "intake": ("full", intake),
    "agents": ("full", agents),
    "idle": ("full", idle),
    "idle without RAGFlow": ("local", idle),
    "ledger": ("full", ledger),
    "mcp": ("full", mcp),
}


def scenario(name: str, root: Path) -> None:
    """One scenario on a copy of its library; its samples and peak memory (MiB) on stdout."""
    kind, measure = SCENARIOS[name]
    with tempfile.TemporaryDirectory(dir=root) as folder:
        copy = Path(folder) / kind
        shutil.copytree(root / kind, copy)
        with library(copy, ragflow=kind == "full") as lib:
            samples = measure(lib, copy)
    if name == "mcp":  # the server is the only child that ends as one of this process
        peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    else:
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    suffix = " (no RAGFlow)" if kind == "local" else ""
    print(json.dumps({"ms": {k + suffix: v for k, v in samples.items()}, "peak": peak / 1024}))


def run(root: Path, out: Path, names: list[str]) -> None:
    import agent_native_research_library as package

    report: dict[str, Any] = {
        "source": str(Path(package.__file__).parent),
        "ms": {},
        "peak_mib": {},
    }
    for name in names or SCENARIOS:
        done = subprocess.run(  # noqa: S603 - this script
            [sys.executable, __file__, "scenario", name, str(root)],
            stdout=subprocess.PIPE,
            text=True,
            check=True,
        )
        result = json.loads(done.stdout.splitlines()[-1])
        report["peak_mib"][name] = round(result["peak"], 1)
        for key, samples in result["ms"].items():
            report["ms"][key] = {
                "median": round(statistics.median(samples), 3),
                "min": round(min(samples), 3),
                "max": round(max(samples), 3),
                "n": len(samples),
            }
    out.write_text(json.dumps(report, indent=1))


def compare(before: list[Path], after: list[Path]) -> None:
    """Medians over the runs of each side, their range, and the change."""
    sides = [[json.loads(p.read_text()) for p in side] for side in (before, after)]
    rows = [("ms", k) for k in sides[0][0]["ms"]] + [("MiB", k) for k in sides[0][0]["peak_mib"]]
    print(f"| {'scenario':34} | before (range) | after (range) | change |\n|---|---|---|---|")
    for unit, key in rows:
        cells, medians = [], []
        for side in sides:
            values = [r["ms"][key]["median"] if unit == "ms" else r["peak_mib"][key] for r in side]
            medians.append(statistics.median(values))
            cells.append(f"{medians[-1]:.1f} ({min(values):.1f}-{max(values):.1f})")
        change = (medians[1] / medians[0] - 1) * 100
        print(
            f"| {('peak MiB: ' * (unit == 'MiB') + key):34} | {' | '.join(cells)} | {change:+.0f}% |"
        )


if __name__ == "__main__":
    command, *rest = sys.argv[1:]
    if command == "compare":  # compare BEFORE.json... -- AFTER.json...
        cut = rest.index("--")
        compare([Path(p) for p in rest[:cut]], [Path(p) for p in rest[cut + 1 :]])
    elif command == "scenario":
        scenario(rest[0], Path(rest[1]).resolve())
    elif command == "run":
        run(Path(rest[0]).resolve(), Path(rest[1]), rest[2:])
    else:
        {"seed": seed, "serve": serve}[command](Path(rest[0]).resolve())
