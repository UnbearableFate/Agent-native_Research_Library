# Using the library with ARS (academic-research-suite)

The library exports a **snapshot** that ARS reads as a user-supplied Material Passport
(`literature_corpus[]` + `rejection_log`). The library never edits ARS, never writes into an ARS
checkout, and ARS never writes back into the library. Both ARS distributions are supported with
the same export; only the location of the upstream validator differs.

| Distribution | Where the validator lives (relative to the checkout) |
| --- | --- |
| Claude Code ARS (`Imbad0202/academic-research-skills`) | `scripts/check_literature_corpus_schema.py` |
| Codex ARS (`ars-codex` plugin) | `skills/academic-research-suite/ars/scripts/check_literature_corpus_schema.py` |

## 1. Export a passport

```bash
# a research question: the top-N papers by passage retrieval (a candidate cap, not a recall claim)
research-library export passport --out ~/ars-exports -q "methods reducing preconditioner update cost" \
    --cap 15 --ars-root /path/to/ars --ars-root /path/to/ars-codex/skills/academic-research-suite/ars --bibtex

# an explicit list: complete over exactly the ids given
research-library export passport --out ~/ars-exports -p arxiv:1802.09568 -p arxiv:2409.11321 --bibtex

# everything one project observed, optionally bounded by observation date or publication year
research-library export passport --out ~/ars-exports --project bench --observed-since 2026-12-01
```

Each run creates `<out>/<UTC timestamp>-<mode>/` holding `passport.yaml`, `rejection_log.yaml`,
`export_manifest.json` (and `references.bib` with `--bibtex`; its keys equal the passport
`citation_key` values). The directory is written to staging, validated, and only then renamed into
place. If an upstream validator rejects the export, the command exits 1 and the directory is kept
as `<timestamp>-<mode>-INVALID` for inspection; a valid export is never overwritten. `--ars-root` may be repeated (or set
`$ARS_ROOT`, `os.pathsep`-separated); **every** given upstream validator must pass. `--no-validate`
is recorded in the manifest. `--no-abstract` omits the abstract (abstracts are stored in the
private registry and are never transmitted anywhere by the library).

## 2. What is, and is not, claimed in the passport

- Fields come from registry metadata and the archive. Nothing is invented: unknown venue types stay
  `unknown`, `source_verification_method` is `none`, and `source_verified_against_original` is
  `false`. A metadata match is **not** claim verification; that is ARS's integrity gate's job.
- `source_acquired: true` only when a verified PDF is archived. A metadata-only paper is exported
  with `source_acquired: false` and its access state, so ARS does not believe a source exists.
- A `--question` export is a retrieval top-N (the manifest records the retrieval mode, candidate
  cap and per-candidate rank/score). Explicit lists and project enumerations are marked
  `complete_enumeration`. Neither is a claim that the library holds the literature on a topic.
- Papers that were requested but not included are never silently dropped: a paper the library
  holds but whose metadata is too thin for a schema-valid entry (no title, authors or year) goes
  into `rejection_log.yaml` with the missing fields; unknown ids and papers removed by a filter
  are listed in `export_manifest.json` under `omitted` with the reason.
- The passport is a read-only snapshot: re-exporting never overwrites an earlier export.

## 3. Claude Code ARS workflow

1. Install ARS as the upstream documents (the library does not vendor or patch it).
2. Export a passport as above, then name that path when ARS asks for the Material Passport.
3. Start the ARS pipeline (`deep-research` → `academic-paper`) and use the library MCP tools
   (`search_local`, `fetch_paper`, `read_paper`, `record_access`) for new sources. New archival
   goes through the library gateway, so every source gets an integrity-checked archive entry and
   an observation receipt.
4. Re-export at the end of the task for the final snapshot; compare with
   `research-library get <id>` when a source needs to be re-checked.

## 4. Codex ARS workflow

Same as above. Point `--ars-root` at `.../skills/academic-research-suite/ars` of the Codex plugin
so the Codex distribution's own validator also runs. Codex has no capture hook, so the task-end
`research-library reconcile REPORT.md --agent codex --task-id T` records `cited` observations for
identifiers found in the report (scope stays `unknown`); see `docs/capture.md`.

## 5. What has been verified (and what has not)

See `reports/P3.md` for the evidence. In short: the exports validate under both upstream
validators and the upstream checkouts were not modified. An end-to-end **ARS session** in either
distribution was not run in this environment (neither is installed as an agent skill), so those
smoke tests are marked NOT RUN rather than inferred from the schema validation.
