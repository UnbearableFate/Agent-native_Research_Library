#!/usr/bin/env python3
"""ADR 0011 phase B live check: the dataset marker against the real RAGFlow, and a relocation on
the NFS home. No LLM, no Semantic Scholar traffic, no parsing.

    .venv/bin/python scripts/m3_gate_b.py reports/m3_gate_b.json

Test libraries only: each has its own config file and home under
``~/.local/share/rl-m3-tests/``, and the dataset names are new (checked against the production
registry, opened read-only, and RAGFlow). The production dataset is only read (its description,
before and after). Every RAGFlow dataset this script creates is deleted at the end.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from agent_native_research_library import maintenance, service  # noqa: E402
from agent_native_research_library.config import load_config  # noqa: E402
from agent_native_research_library.errors import DatasetNotOurs  # noqa: E402
from agent_native_research_library.library import Library, dataset_marker  # noqa: E402

TAG = time.strftime("%y%m%d")
STAMP = int(time.time())
PROD_REGISTRY = Path("~/.local/share/research-library/registry.sqlite3").expanduser()
PROD_DATASET_ID = "58141f4a25b44c3d805a1e3aac87a8dc"
results: list[dict[str, Any]] = []


def check(name: str, ok: bool, detail: Any = None) -> None:
    results.append({"check": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name, "" if ok else f"-> {str(detail)[:300]}", flush=True)


def make_library(base: Path, name: str, dataset: str, extra: str = "") -> tuple[Path, Library]:
    home = base / name / "home"
    cfg = base / name / "config.yaml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(f"library:\n  home: {home}\n{extra}ragflow:\n  primary_dataset: {dataset}\n")
    return cfg, Library(load_config(cfg))


def tiny_pdf(tag: str) -> bytes:
    body = f"%PDF-1.4\n% {tag}\n1 0 obj<</Type/Catalog>>endobj\n" + "%" * 200 + f"\n{tag}\n%%EOF\n"
    return body.encode()


def main() -> int:
    out_path = Path(sys.argv[1])
    base = Path(f"~/.local/share/rl-m3-tests/gateb-{TAG}-{STAMP}").expanduser()
    base.mkdir(parents=True)
    names = {k: f"papers-m3-gateb-{TAG}-{STAMP % 100000}-{k}" for k in ("a", "raw", "old")}
    created: list[str] = []
    git = ["git", "-C", str(ROOT)]
    meta: dict[str, Any] = {
        "commit": subprocess.run(  # noqa: S603
            [*git, "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip(),
        "code_changed_since_commit": bool(
            subprocess.run(  # noqa: S603
                [*git, "status", "--porcelain", "src", "scripts"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
        ),
        "base": str(base),
        "datasets": names,
        "started": time.time(),
    }
    try:
        con = sqlite3.connect(f"file:{PROD_REGISTRY}?mode=ro", uri=True)
        try:
            prod_names = {r[0] for r in con.execute("SELECT name FROM datasets")}
        finally:
            con.close()
        inbox = base / "inbox"
        inbox.mkdir()
        extra = f"  import_dirs: [{inbox}]\n"
        cfg_a, lib_a = make_library(base, "a", names["a"], extra)
        rf = lib_a.ragflow()
        check(
            "dataset names unused (production registry, RAGFlow)",
            not (set(names.values()) & prod_names)
            and all(rf.find_dataset(n) is None for n in names.values()),
        )
        prod_before = rf.get_dataset(PROD_DATASET_ID).get("description")

        # 1. a new dataset gets the marker at creation, and it reads back from RAGFlow
        row = lib_a.ensure_dataset(names["a"])
        created.append(row["ragflow_id"])
        remote = rf.get_dataset(row["ragflow_id"])
        check(
            "new dataset carries this library's marker (read back from RAGFlow)",
            remote.get("description") == dataset_marker(lib_a.registry.library_id()),
            remote.get("description"),
        )
        again = Library(load_config(cfg_a))  # another process of the same library
        check("the same library in another process uses it", bool(again.ensure_dataset(names["a"])))

        # 2. another home configured with the same dataset name is refused
        _, lib_b = make_library(base, "b", names["a"])
        try:
            lib_b.ensure_dataset(names["a"])
            check("another home on the same dataset name is refused", False, "accepted")
        except DatasetNotOurs as e:
            check(
                "another home on the same dataset name is refused",
                e.owner == lib_a.registry.library_id()
                and lib_b.registry.get_dataset(names["a"]) is None,
                e.message,
            )

        # 3. an existing dataset without a marker that the registry does not know is refused
        raw = rf.create_dataset(names["raw"], lib_a.cfg.ragflow.embedding_model_ref)
        created.append(raw["id"])
        _, lib_c = make_library(base, "c", names["raw"])
        try:
            lib_c.ensure_dataset(names["raw"])
            check("an unknown unmarked dataset is refused (production's case)", False, "accepted")
        except DatasetNotOurs as e:
            check(
                "an unknown unmarked dataset is refused (production's case)",
                e.owner is None,
                e.message,
            )

        # 4. a dataset the registry knows, without a marker, is marked on first use; text is kept
        cfg_d, lib_d = make_library(base, "d", names["old"])
        rid = lib_d.ensure_dataset(names["old"])["ragflow_id"]
        created.append(rid)
        rf.update_dataset(rid, description="owner text")  # as before migration 0008
        volatile = ("description", "update_time", "update_date")
        before = {k: v for k, v in rf.get_dataset(rid).items() if k not in volatile}
        Library(load_config(cfg_d)).ensure_dataset(names["old"])
        after_ds = rf.get_dataset(rid)
        desc = after_ds.get("description")
        check(
            "a known unmarked dataset is marked on first use, keeping its description",
            desc == "owner text\n" + dataset_marker(lib_d.registry.library_id()),
            desc,
        )
        changed = sorted(
            k
            for k in set(before) | set(after_ds)
            if k not in volatile and before.get(k) != after_ds.get(k)
        )
        check(
            "marking changes nothing but the description (parser config, model, ... kept)",
            not changed,
            changed,
        )

        # 5. relocation on the NFS home
        (inbox / "p.pdf").write_bytes(tiny_pdf(f"gateb-{STAMP}"))
        imp = service.import_pdf(lib_a, str(inbox / "p.pdf"), project="gateb", title="Gate B")
        pid = imp["paper_id"]
        holder = subprocess.Popen(  # noqa: S603 - a process of the old home, open across the move
            [
                sys.executable,
                "-c",
                textwrap.dedent(
                    f"""
                    import sys, time; sys.path.insert(0, {str(SRC)!r})
                    from pathlib import Path
                    from agent_native_research_library.config import load_config
                    from agent_native_research_library.library import Library
                    lib = Library(load_config(Path({str(cfg_a)!r})))
                    with lib.registry.write() as db:
                        db.execute("INSERT INTO search_runs(run_id,query,mode,sources_json,created_at) VALUES('gate-before','before the move','online','[]','fixture')")
                    print("ready", flush=True)
                    sys.stdin.readline()
                    try:
                        with lib.registry.write() as db:
                            db.execute("INSERT INTO search_runs(run_id,query,mode,sources_json,created_at) VALUES('gate-after','after the move','online','[]','fixture')")
                        print("wrote")
                    except Exception as e:
                        print(getattr(e, "code", type(e).__name__))
                    """
                ),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert holder.stdout is not None and holder.stdin is not None
        check(
            "a process of the old home wrote before the move",
            holder.stdout.readline().strip() == "ready",
        )
        new_home = base / "a-moved"
        t0 = time.time()
        moved = maintenance.relocate(lib_a, new_home)
        meta["relocate_s"] = round(time.time() - t0, 2)
        holder.stdin.write("\n")
        holder.stdin.flush()
        verdict = holder.stdout.readline().strip()
        holder.wait(timeout=30)
        check(
            "that process can no longer write after the move", verdict == "library_moved", verdict
        )
        cfg_new = base / "a-moved.yaml"
        cfg_new.write_text(
            f"library:\n  home: {new_home}\n{extra}ragflow:\n  primary_dataset: {names['a']}\n"
        )
        lib_new = Library(load_config(cfg_new))
        ver = maintenance.verify_archive(lib_new)
        paper = service.get_paper(lib_new, pid)
        check(
            "the new home is complete (archive verified, paths repointed, same library id)",
            ver["ok"]
            and ver["artifacts"] == 1
            and all(
                str(v["path"]).startswith(str(new_home)) for v in paper["versions"] if v.get("path")
            )
            and lib_new.registry.library_id() == lib_a.registry.library_id(),
            {"verify": ver, "moved": moved["moved_to"]},
        )
        check(
            "the new home uses the dataset (the marker moved with the id)",
            bool(lib_new.ensure_dataset(names["a"])),
        )
        doc_old = {c["check"]: c for c in service.doctor(Library(load_config(cfg_a)))["checks"]}
        doc_new = {c["check"]: c for c in service.doctor(lib_new)["checks"]}
        check(
            "doctor: the old home reports the move, the new one names the library",
            doc_old.get("relocation", {}).get("level") == "fail"
            and "relocation" not in doc_new
            and doc_new["library"]["home"] == str(new_home)
            and doc_new.get("dataset_owner", {}).get("level") == "ok",
            {"old": doc_old.get("relocation"), "new": doc_new.get("library")},
        )
        w = subprocess.run(  # noqa: S603
            [
                sys.executable,
                "-m",
                "agent_native_research_library.cli",
                "--config",
                str(cfg_a),
                "worker",
            ],
            env=dict(os.environ, PYTHONPATH=str(SRC)),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        check(
            "a worker started on the old home stops at once with library_moved",
            w.returncode == 1 and "library_moved" in w.stderr,
            w.stderr[-300:],
        )
        check(
            "the production dataset's description is unchanged",
            rf.get_dataset(PROD_DATASET_ID).get("description") == prod_before,
            prod_before,
        )
    except Exception as e:  # noqa: BLE001
        check("gate ran to the end", False, f"{type(e).__name__}: {e}")
    finally:
        if created:
            try:
                rf.delete_datasets(created)
                left = [n for n in names.values() if rf.find_dataset(n) is not None]
                check("test datasets deleted from RAGFlow", not left, left)
            except Exception as e:  # noqa: BLE001
                check("test datasets deleted from RAGFlow", False, str(e))
        meta["finished"] = time.time()
        ok = all(r["ok"] for r in results)
        out = {"gate": "m3-phase-b-live", "ok": ok, "meta": meta, "checks": results}
        out_path.write_text(json.dumps(out, indent=1, default=str) + "\n")
        print("OK" if ok else "FAILED", f"{sum(r['ok'] for r in results)}/{len(results)}")
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
