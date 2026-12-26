---
name: novelty-check
description: Find the nearest work to a proposal without a verdict, or compare claims formally against prior art with optional independent challenge. Not a general field survey.
---

# Novelty: reuse candidates, not claim coverage

Honor the requested depth. Use [acquisition.md](../ordinary-research-survey/acquisition.md), [search-strategy.md](../ordinary-research-survey/search-strategy.md) and [evidence.md](../ordinary-research-survey/evidence.md). For formal acquisition use `novelty-check.standard` or `novelty-check.rigorous`; for model policy use `novelty-check`. Never put private claims or novel combinations in public queries, reasons, caches or amendments. Use safe components even for local search. Without trusted and authorized confidential storage keep comparison private, skip state, write and export tools, and disclose missing persistence.

- **Quick**: direct lookup and search for nearest originals. Give leads, dates and unresolved differences, not a verdict. No bind, formal write, review or upgrade to Standard. Leave prior verdicts untouched.
- **Standard**: perform the formal comparison, state it was not independently reviewed and write no review row. Identify historical reviews separately.
- **Rigorous**: add the independent challenge below. If it cannot be completed, report `not_completed` and why.

## Formal comparison

1. **Freeze before discovery.** Fix project, proposal ID (e.g. H01), cutoff, setting, budget and inputs. Inspect `get_novelty_state` and relevant prior pairs. Prefer authorized `select_working_pair` for matching public scope; recheck current usability on resume. For confirmed knowledge use `list_dossiers.latest_confirmed_pair`, open the named inventory via `get_dossier`, follow its `base_survey` pin and verify IDs, revisions, digests and `pair_state=confirmed_pair`. Missing or divergent pins are gaps, not prerequisites. Use `save_claims` with project-unique IDs such as H01.C1, kind mechanism/setup/finding, text, necessary conditions and `hypothesis=true` for untested findings. Treat a combination as its own mechanism including signal, timing and interaction. Reuse IDs for refinements, not new hypotheses. Reread the proposal and claim revisions.
2. **Try to refute each revision.** Record actual attempts for `window` (recent two years through cutoff, start year required), `unbounded` (mechanism search without a start year), `rephrase` (alternative domain terms) and `citation` (backward and forward). Include `claim_id`, `claim_revision` and cutoff for each. Check recent preprints where relevant. Reconcile receipt history against current state. Preserve failed routes even if another source answered; absence of warnings does not prove coverage. Prefill, domain and earlier revision searches are leads only.
3. **Compare.** Build a candidate × necessary condition matrix: satisfied / explicitly different / unstated. Identify the first timely version containing the mechanism. Store short located facts separately from judgments via `save_evidence` with `expected_claim_revision`, paper ID, the version ID actually read, basis, locator and contiguous excerpt. Check contradictory passages. A verified quote is not equivalence. Keep unsupported non-paper evidence as versioned public notes only if authorized.
4. **Judge.** Use `save_assessment` with `expected_claim_revision`, cutoff date, nearest work and locator, covered, remaining, unknown and coverage gaps. `prior_art` requires a single timely work satisfying every condition. `partial_overlap` needs grounded overlap and a specific difference. `no_equivalent_found` is limited to the searched scope, never a priority guarantee. A material unknown, ambiguous decisive date or failed decisive search means `insufficient_evidence`. Preserve warnings. For either write, on revision conflict reread state and redo affected searches, evidence and comparison, never just relabel. On uncertain assessment write reconcile state before appending a revision.

## Rigorous challenge only

Check sharing, storage and index authority **before** `export_review_packet`. Even `include_proposal=false` exposes claims and excerpts. Verify the closest originals yourself before dispatch. Send no verdicts. Use the shared independent-review procedure with a fresh verified cross-family reviewer or record `not_completed` and the reason where permitted. Recheck proposal text and revisions. Bind `save_review` to the exact packet's `proposal_revision` and `claim_revisions`; re-evaluate on conflicts. Resolve challenges against originals and update affected assessments.

## Finish formal work

Use `export_novelty_report` for this proposal where authorized. Identify input pins, actual gaps, unresolved conditions, review state and dispositions; a stale review or export does not imply approval. Only independently verified **public** corrections may become a separate Deep Patch lead. Give target label, parent revision and digest, affected card, factual correction, public source/version/locator and uncertainty. Never transfer private claims, signals, verdicts or coverage credit, infer a domain gap from absence, advance the domain cutoff or confirm drafts.
