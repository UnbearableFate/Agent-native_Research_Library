# Minimum table set and Unix ownership

Schema 17 adds one mandatory receipts table to the `develop` baseline at `cf40f9d`: **28 ordinary tables**, including `autonomy_v1`. Preserve all current workflows and stored research. Count ordinary registry tables separately from indexes, optional extensions and auxiliary databases. A fresh registry after migration 15 has **27 ordinary tables**, plus two full-text virtual tables and ten SQLite-managed shadow tables (`PRAGMA table_list`). Keep all 27 baseline tables. Retiring the historical association would leave 27 including receipts; that requires a separate data audit. This is a minimum-change design, not a theoretical minimum after rewriting the application.

## 10 registry tables with `owner_uid`

Use the real Unix UID as an integer. Scope the following keys and lookups, not just the returned rows. Keep generated global IDs stable. Use `NOT NULL` for authored records; `jobs` also contains system work.

| Table | What must distinguish authors |
| --- | --- |
| `observations` | `(owner_uid, event_id)` for recorded actions, including worker-created events. |
| `annotations` | `(owner_uid, idempotency_key)` for notes and retries. |
| `search_runs` | `(owner_uid, project, receipt_id)` for non-null receipts; keep `run_id` global. |
| `jobs` | Scope user submission retry keys by the submitting UID. Leave UID null for global derived work and keep its deduplication global. Capture the submitter, never the worker. |
| `survey_items` | `(owner_uid, submission_id, item_id)`. Joining through `job_id` alone cannot prevent the current primary key from rejecting another user's identical labels. Enforce matching job and item owners in the same write, preferably with a composite foreign key. |
| `novelty_proposals` | `(owner_uid, project, proposal_id, revision)`. |
| `novelty_claims` | `(owner_uid, project, claim_id, revision)`. A claim can exist without a proposal text row. |
| `novelty_evidence` | Author, import retry key and claim lookup. Historical evidence may lack a claim. |
| `novelty_assessments` | Author, target claim and assessment revision sequence. |
| `novelty_reviews` | Recording account and exact proposal/claim scope. For a different author's target, distinguish the target UID in the scope from the recording UID. |

In any reference to another author's local name, bind the target by global ID or by the target author's UID and exact local key. An unqualified label or project is insufficient. Never use an input author selector as the writer's identity.

## Five shared Deep Research tables: two attribution fields, no ownership

All members can contribute to the same history. Never filter these tables by the caller's UID or include it in uniqueness constraints.

- `dossiers.author_uid` records the contributor of each revision, including drafts and explicit confirmations. Keep `(label, kind, revision)` global. Check the expected head before appending; preserve earlier revisions.
- `research_reviews.author_uid` records the account contributing the review, not the author of the reviewed input. Preserve separate reviewer-model evidence.
- `dossier_citations`, `dossier_pins` and `research_review_links` need no UID. Use exact dossier and review IDs across contributors. Preserve the distinction between reviewed inputs and subsequent resolutions.

## 11 other registry tables without UID

- Shared papers and identifiers (6): `papers`, `identifiers`, `identity_conflicts`, `versions`, `citation_keys`, `paper_dates`. Record who obtained or read a paper in `observations`, not on the paper.
- Shared search infrastructure (3): `datasets`, `index_documents`, `text_passages`. Preserve the associated full-text indexes.
- Library management (2): `library_meta`, `schema_migrations`.

## One conditional retirement

`search_run_papers` needs no UID: `run_id` already identifies the parent. The current receipt writer stores partial hits in `search_runs.top_hits_json`, not complete ranked links. `dossiers._staleness` and the historical transfer tool still use the links. Check each real store before removal. Keep the table unless empty or the exact run, paper and rank relationships have been preserved and verified, including first-seen results and transfer/restore. Remove dependent reads and transfer assumptions in the same change. No production rows were inspected.

## Outside the 27-table count

- Migration 16 makes `autonomy_v1` mandatory and migration 17 adds `owner_uid` to its operation key. This scopes retries and working sets, not ownership of published dossier revisions.
- In the acquisition ledger, add `owner_uid` to `accounts` and include UID in new account identity alongside issuer, actual library ID and task. Preserve previous account IDs and resolve existing tasks during migration. Runs, usage, stops and scheduling records inherit through `account` or `run`; check ownership on control and resume. Keep all 13 ledger tables. The scheduling table `grants` is unrelated to the removed YAML permission switches.
- Keep native search and query-cache tables. Native indexes are shared. Scope session-cache keys by UID when sharing cache storage; do not add UID to every cached object.

Before rollout, map historical authors explicitly, reject ambiguous mappings, and test two users reusing the same local keys. Verify retries after a worker restart, a single shared archive copy, independent personal records, shared dossier revisions and refusal of cross-user edits to personal records. See the [offline migration](../../unix-upgrade.md) before opening an older store.
