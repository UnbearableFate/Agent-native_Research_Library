# Autonomous research: design and execution plan

**Status:** Proposed, not implemented. **Baseline:** `develop` at `7efb48d`, 2026-12-16. **Scope:** the discovery policy, MCP and shared services, four research skills, and their host integration. This is a design for future changes, not authorization to run research, share data, spend money or modify an installation.

## 1. Outcome and boundaries

A user should be able to ask for a result, not supervise a procedure. For example, “Investigate this field, identify the most important open problems and check my proposed mechanism” should produce a grounded comparison and a bounded novelty assessment without questions about directories, search rounds, model choice, saving or switching skills. If no reviewer is available, the user should still receive the findings, with the missing independent check identified.

**Keep enforcement close to the risk.** The service enforces integrity; the host enforces permissions, resource limits and process lifetimes; the agent chooses research methods and explains conclusions. A configuration preference is never a grant of authority.

| Rule class | Examples | Treatment |
|---|---|---|
| Invariant | Authorized destinations and files, actual reads and attempts, exact evidence versions, atomic writes, resource ceilings | Enforce at the relevant boundary. Refuse the unsafe operation, not unrelated work. |
| Default | Reuse holdings, archive permitted public sources, save private drafts in authorized storage, prefer independent review for consequential findings | Apply without a question when permitted. Respect explicit user constraints and stronger host rules. |
| Heuristic | Two rounds, five lenses, two teams, fixed time windows, Scout count, dual extraction, page-image counts | Use when they improve the answer. Do not make them universal completion criteria. |

**Ask only when the answer changes what can safely or usefully be delivered.** Infer scope, baseline, setting, cutoff (today unless specified), questions, depth, project, IDs, workspace and recovery point from trusted context. Clarify an ambiguity only if plausible interpretations materially change the work and no useful common first step exists. Honor requested checkpoints. If new authority, spending or an irreversible change is indispensable, request only that decision. Otherwise take the safe alternative. At a budget limit, stop new work and return the useful partial result; never silently increase the limit.

## 2. What actually blocks work today

The implementation, not earlier plans, is the baseline. Python paths below are relative to `src/agent_native_research_library/`.

| Surface | Current behavior | Consequence for implementation |
|---|---|---|
| `integrations/research-library.md`, `mcp_server.py:create_server`, tool help and shared guides | Multiple prompts prescribe local-first discovery and detailed procedures. `retrieval.py` already records qualifying reads. | Change all prompt surfaces together. Do not double-log a `read_paper` read. A host may still require local-first discovery. |
| `research_policy.py`, `config.py` | Dispatch hints, not permission or execution. Default Scout ceilings are 5 for Ordinary/legacy and 16 otherwise; explicit overrides win. | Query policy when dispatch is relevant, not for every question. No valid policy or delegation permission means direct work, not a permission loop. |
| `survey_intake.py`, `search_receipts.py` | File roots, type, identity, quotas, idempotency and evidence scope are enforced. Batch limits are 250 intake items and 100 receipts; a receipt holds at most 50 representative hits. | Automate preflight, batching and recovery. Do not loosen the checks or silently truncate evidence. |
| `dossiers.py:save_pair`, `pair_state`, `refresh.py:_plan` | Atomic draft pair save already exists in CLI. Owner confirmation uses two checkpointed saves. Refresh selects only `_latest_confirmed_pair`; no pair raises `no_confirmed_pair`. | A skill edit cannot unlock automatic refresh. Introduce a separate, explicit working baseline without redefining confirmation. |
| `audit.py`, `research_reviews.py`, `novelty.py` | A checkpoint is not a truth certificate. Unindexed quotes can remain pending. Independent completion is identity- and input-sensitive. Many novelty coverage gaps are warnings, not save failures. | Keep pending, stale and missing evidence visible. Separate eligibility for reuse from the ability to answer, export or save a draft. |
| `prefill.py` and `skills/research-prefill/SKILL.md` | The CLI coordinates reservations, intents and snapshots. It is not an unattended host. Explicit start and post-closure drain permission are procedural requirements. | Never remove supervision by prompt alone. Bounded foreground intake is different from starting an extra discovery campaign. |

## 3. Target behavior

### 3.1 One shared interaction and evidence contract

- **Route by need.** Explain concepts or analyze supplied material directly when no external evidence is needed. Resolve a known identifier directly. For literature discovery, reuse relevant holdings; independent freshness searches may overlap local lookup where the host permits. Check existing domain knowledge before rebuilding. A library outage is not a negative search result.
- **Read what matters.** Search hits, outlines, generated notes and abstract screens are leads, not full-text reads. Pin the edition and locator for decisive claims. Preserve physical PDF pages versus parser positions and snapshot lines. Choose native text, index or the pinned page image by reliability. Cross-check consequential numbers, layout ambiguities and discrepancies; do not require two text passes for every table or a written justification at a fixed image count. No weakening of the strict save/confirmation audit.
- **Search adaptively.** Start with likely evidence, pursue counterexamples, conflicts, historical names and missing coverage. Stop at sufficient support, diminishing returns or the authorized limit. Preserve actual attempts for replayable work, including failures. A successful zero differs from a failed or unissued query. Reuse candidates, not fictitious attempts or independent confirmations.
- **Delegate only if useful and authorized.** Cap live work by the applicable policy, shared host capacity, provider limits and remaining budget. A timeout does not release a slot. Without safe isolation or authorization, work directly. Keep actual identity and limitations for an independent review; same-family feedback is advisory. Never infer sharing permission from a model list, project label or `include_proposal=false`.
- **Keep routine operations quiet.** Report findings, sources, consequential uncertainty and persistence or review failures relevant to the request. Keep detailed logs available for recovery. Do not ask whether to retry, continue, save, switch skills or use a safe fallback.

### 3.2 Skill-specific changes

| Skill | Automatic behavior | Boundary to keep |
|---|---|---|
| `ordinary-research-survey` | Direct answer or focused survey. Reuse exact editions, submit permitted public materials incrementally, answer from actual reads without waiting for indexing. | No required run directory, formal ledger, reviewer or dossier. Distinguish queued from archived and verified. |
| `deep-research` | Infer build, refresh or patch. Persist a compact resumable brief, pins and first incomplete step. Adapt RQs, lenses and rounds. Produce the requested analysis; create both views only for a reusable pair. | Preserve scope changes, cutoff, matched conditions, counterevidence and stable problem IDs. Grade support as strong, moderate, preliminary, hypothesized or contested separately from importance. Never manufacture an inventory to satisfy a schema. A patch cannot advance global coverage. |
| `novelty-check` | Infer Quick (nearest-work screen), Standard (claim-level comparison) or Rigorous (replayable coverage and independent challenge). Escalate when close matches or stakes warrant it. Share candidate discovery across claims, compare each revision independently. | Quick is provisional, not a formal absence verdict. A formal result retains claims, conditions, actual routes, version dates and warnings. One timely work must satisfy all conditions for `prior_art`. Missing discriminating evidence stays insufficient. Do not reuse another claim's coverage. |
| `research-prefill` | Fill run ID, eligible routes, parent snapshot, cutoff, root, finite limits and deadline from trusted policy. Choose only compatible snapshots; on ambiguity start cold rather than trusting an arbitrary directory. | Abstract-only screening, no synthesis. Keep reservations, rate limits, retry accounting, pressure stops, conflict isolation and reconciliation. Extra discovery and post-stop local intake require policy coverage; see D2. |

A combined task can move between these behaviors without asking the user to choose a skill. Keep private proposals and their claim-level records separate from reusable public knowledge. Never publish a private combination as a search query, Scout brief or public amendment. Retain English authored artifacts, verbatim source material and user-language conversation.

### 3.3 Reusable knowledge without implied owner approval

Model **validation, review, reuse and owner confirmation as separate facts**, not a single status ladder. A reviewed draft can still fail validation. A validated working pair is neither a human endorsement nor proof of complete field coverage.

1. Keep `confirmed`, `confirmed_pair`, `latest_confirmed_pair` and current CLI confirmation semantics unchanged. No automatic confirmation, including on migration. Do not introduce a second manual approval flow for routine work.
2. Add a working-pair eligibility record bound to **both** dossier IDs, revisions, digests, verified inventory-to-survey pin, label, cutoff, project, scope and policy version. Store checkpoint outcome, material gaps and exact-input review references separately. Prefer additive storage; do not mutate historical revisions. Legacy drafts do not qualify by age or by matching text alone.
3. Require a fresh strict checkpoint for both exact texts, intact links and compatible scope. A duplicate `save_pair` can reuse an old audit and is **not** fresh validation. For the first release exclude unresolved citations, unverified quotations and declared material gaps from automatic eligibility even when not strict audit errors. Require review only per D1. A completed review must cover both current inputs; author edits do not inherit it. No audit can infer scientific correctness or completeness from text matching.
4. Add an explicit `usable` selection mode to listing/lookup and refresh. Keep legacy calls confirmed-only. Among eligible compatible pairs at or before the requested cutoff, prefer the newest cutoff, then owner confirmation, then exact-input review, then newest inventory revision. Never join per-kind heads. Return selection reason, pins and trust facts. Recheck eligibility on use; reject invalidated evidence, changed policy or stale inputs. If validation cannot be established, fall back to a compatible confirmed baseline with limitations or rebuild from originals. Never silently replace an explicitly requested pin.
5. Bind the refresh plan to the chosen pins, mode, policy and receipt lineage. Check again before accepting resumed work; replan on drift. With no replay history, research the missing routes rather than claiming a refresh was executed. Keep previous confirmed results visible throughout.

**Write surface:** add a draft-only pair tool to the `research` profile backed by `dossiers.save_pair`, not a second implementation. Accept bounded text, not arbitrary host paths. Retain expected heads, digest declaration, atomic rollback and idempotent replay. Provide a bounded audit/validation operation and a read-only refresh planner for MCP-only hosts. Never expose an owner-confirmation flag on the automatic write path. If CLI and MCP cannot be verified as the same library, do not mix them. Keep local authorized drafts when writes are unavailable.

### 3.4 Policy and deterministic helpers

Extend validated configuration and `get_research_policy` additively; old clients and explicit overrides keep working. Keep policy small: research depth, working-pair selection, review preference, allowed retention, and optional foreground Prefill envelope. The effective action is the intersection of user intent, trusted configuration, host permission and remaining capacity. Missing permissions never expand access. Unknown configuration fields are currently forbidden: ship the loader before enabling new keys. Do not rewrite personal settings.

Move predictable work into small operations, not an MCP agent launcher:

- **Source intake:** resolve identifiers and editions in batches, reuse archived bytes, allocate safe staging under configured roots, generate stable operation IDs and split batches. Retain per-item results. Retry lost acknowledgements with identical payloads; correct rejected items only. Quarantine identity conflicts and continue independent items. Downloads remain host-controlled.
- **Reads and receipts:** use existing automatic read observations. Record external access only when actually observed. A host adapter may capture attempts, counts and filters; the agent adds intent and relevant claims. Without instrumentation use the existing explicit receipt path. Never invent counts, queries or coverage. Keep private terms and credentials out of shared logs.
- **Recovery:** prefer one progress snapshot at resume or a meaningful completion event over polling. Index unavailable → use native text/snapshots where valid. Reviewer unavailable → mark independent review missing, continue the answer. Checkpoint incomplete → retain draft, do not promote. Stale head → reread and rebase, never blind overwrite. Budget exhausted → close admission, settle known work and return partial results.

## 4. Execution plan

Each increment should be independently reviewable and reversible. Update this document with actual behavior, deviations and measured results as work lands. No step assumes that a proposed tool already exists.

| Order | Change set | Exit criteria |
|---|---|---|
| **P0.1 — baseline and interaction** | Capture representative user requests and current tool traces. Align `integrations/research-library.md`, `mcp_server.py` instructions/help, both shared guides, all four `SKILL.md` files and `README.md`. Move detailed CLI examples to on-demand references if needed. | Routine questions require no setup prompts; no extra policy call just to answer. Old servers still work. Existing local-first host instructions and explicit Prefill boundaries remain effective until changed at their source. |
| **P0.2 — skill behavior** | Add adaptive depth, evidence checks, direct fallbacks and provisional labels. Keep tested CLI examples and receipt requirements for formal work. | No invented coverage, orphaned citations, hidden material gaps or unnecessary review questions in the scenario suite. No schema change. |
| **P1.1 — policy and MCP parity** | Implement typed defaults in `config.py`, `config.example.yaml` and `research_policy.py`. Add draft, validation and planning wrappers with tool visibility tests. Update split-profile documentation. | Old configuration loads unchanged. Invalid policy cannot increase permissions. Core does not gain dossier writes. MCP and CLI agree on all-or-neither writes, stale heads and errors. |
| **P1.2 — working baseline** | Implement eligibility, migration, selector, refresh integration and pin-aware resume in `dossiers.py`, `audit.py`, `refresh.py`, CLI and MCP. Inspect backup/restore and transfer handling for any new records. Gate activation on D1. | A permitted unattended working pair can seed a refresh without changing owner-confirmed state. Tampered, stale, partial and incompatible inputs cannot qualify. Existing confirmed-only users see unchanged results. |
| **P2.1 — reduce bookkeeping** | Add batch preflight/intake and host-side receipt capture where supported. Reuse existing validation, read tracking and progress services. | Duplicate imports, lost acknowledgements, invalid items, source conflicts, partial batches and unavailable host events have tested recovery. Compare tool calls and manual bookkeeping with P0.1. |
| **P2.2 — bounded Prefill** | After D2, add configured foreground defaults and an optional local-only settlement policy for already authorized transfers. Separate future unattended execution into a host project. | No extra run without policy and finite limits. No new requests after stop/expiry; settlement cannot fetch or reopen grants. Prove cancellation, restart reconciliation and actual metering before any unattended claim. |

P0 can ship without D1 or D2. P1.2 depends on P1.1; P2.1 can proceed independently of working-pair adoption. P2.2 needs enforceable host limits, not merely a new prompt. No change to the repository's development review rules.

### Verification and release

- **Scenario comparisons:** replay the same fixture requests before and after: concept explanation, supplied source, ordinary survey, combined Deep + Novelty, difficult numerical table, missing index, no Scout/reviewer, sensitive proposal, interrupted pair save, expired Prefill and a user-requested pause. Record avoidable user questions, tool calls, elapsed time, token cost when observable, decisive citations checked, and missed counterexamples against the fixture. Label unavailable measurements unknown. Do not infer quality from fewer calls.
- **Acceptance:** zero routine confirmation questions on unambiguous in-policy tasks; no out-of-scope disclosure, fabricated reads/attempts/reviews, silent promotion or budget overruns; preserve fixture-level decisive findings and counterexamples. Clarification is expected when a material choice cannot be resolved safely. Test negative cases as well as the happy path.
- **Regression:** run `uv run --frozen pytest -q` and `uv run --frozen ruff check`. Focus on `tests/unit/test_mcp_profiles.py`, `test_mcp_server.py`, `test_outline.py`, `test_critical_path_review.py`, `test_critical_path_review_r2.py`, `test_save_pair.py`, `test_release_b.py`, `test_refresh_plan.py`, `test_deep_research.py`, `test_novelty*.py`, `test_survey_intake.py` and `test_prefill.py`. Some tests execute examples from the skills; move their fixtures with the examples rather than deleting the checks. Add migration, downgrade, concurrent-selection and disclosure tests. Distinguish simulated tests from live host trials.
- **Deployment:** release skills, guides, tool descriptions and capability checks together. On the inspected Pi installation skills resolve through the active release, not the development checkout. Verify effective paths and a fresh session. `integrations/install-policy.sh` is opt-in and refuses an outdated block; provide a reviewed replacement diff, not duplicate global instructions. Stronger host instructions continue to apply. No activation from a documentation commit.
- **Rollback:** disable working selection and Prefill expansion independently, restore confirmed-only selection and explicit starts, and revert the released prompt bundle. Keep prior confirmed pairs and all drafts. Back up before migrations; use the tested compatible server or restore procedure rather than assuming old binaries can read a new schema.

## 5. Owner decisions before activation

Only two policy decisions affect the proposed rollout. Neither blocks the initial usability work. Silence leaves the existing authority and spending boundaries in place.

| ID | Decision | Recommended choice | Alternatives and fallback without a decision |
|---|---|---|---|
| **D1** | What may become the automatic **working** baseline for reuse and refresh, without owner confirmation? | **A — validated pair**, with the safeguards in §3.3; prefer independent review and show its absence. This avoids blocking refresh when no reviewer is available. | **B** — additionally require a completed cross-family review of both exact inputs. **C** — confirmed pairs only (current behavior and fallback). None of these grants owner-confirmed status. |
| **D2** | May a research request initiate **additional** foreground Prefill beyond the sources needed for the answer? | **A — only inside an explicitly configured, finite, shared budget** with trusted roots, providers, deadline and host enforcement. Within that grant allow local settlement of already authorized completed transfers after normal expiry, never after an explicit stop or revocation. No background scheduler. | **B** — explicit Prefill request and explicit post-closure drain permission (current behavior and fallback). Missing limits or enforcement also means no automatic expansion. Ordinary in-scope intake remains separate. |
