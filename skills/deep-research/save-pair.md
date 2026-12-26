# Reusable pair: check, review and save

Use one trusted library, UID and project (`$label`) throughout. `$run` is the public study segment. Freeze both expected heads before drafting (zero for absent rows). Work only in the approved private workspace. Never send drafts or paths to an untrusted service.

## Freeze the exact inputs

1. Check each draft locally with `audit_dossier` or `research-library audit "$file" --evidence-mode local_only --all --project "$label"`. Use the frozen survey digest in the inventory. Local audit alone is **not** a complete index checkpoint.
2. Before review checkpoint each frozen file: `research-library audit "$file" --checkpoint --all --project "$label" --json` on the trusted matching library. Verify both digests. A conclusive miss blocks review; correct and refreeze. Timeout, incomplete listing or unavailable index is not success. Without a trusted checkpoint retain authorized drafts and report the gap, not a checked result.
3. Seek authorized independent review using [evidence.md](../ordinary-research-survey/evidence.md). Include the scope, comparison evidence and draft cards. Record `record_research_review` against both exact digests with dispositions or `not_completed` and why where permitted. Check challenges against originals. Changed bytes require new pins, a corrected `Base survey:` line where needed and new checks. Never attach a review of other bytes.

## Choose one save transport

**Stateful MCP** only with a trusted `dossier-write` profile and confirmed staging capability. Call `stage_dossier` with the same target (library ID, project), role `survey` then `inventory`, in one private session. Verify both digests and the inventory link. Use `save_draft_pair` with the two handle/digest pairs, expected heads, label, cutoff, study task ID, `checkpoint=true`, `evidence_mode="available_index"` and a stable operation ID. Handles expire after 900 seconds. After reconnect or lost acknowledgement, look up `draft_receipt` for that target and operation **before** restaging. If absent, restage only the identical bytes and replay the same operation. Keep stage handles out of files.

**Trusted same-library CLI**, when chosen instead of MCP: use matching heads and checkpoints. Omit `--review-id "$review"` without a matching recorded review.

```sh
research-library dossier save-pair "$label" --survey survey.md --inventory problem_inventory.md --cutoff "$cutoff" --project "$label" --task-id "$run" --expected-survey "$survey_head" --expected-inventory "$inventory_head" --review-id "$review" --checkpoint --json
```

If the CLI acknowledgement is lost, reconcile exact stored pins before any identical retry. A duplicate is not a fresh audit. Never switch transports to escape a rejection or an uncertain commit. If neither is safe, retain authorized drafts and explain the gap. On `stale_head` read changes, rebase, refreeze and recheck.

**Matching returned pins complete the save**, even if later reporting fails. Keep exact IDs, revisions and digests. If working eligibility is requested, use `validate_working_pair` separately with exact heads, the frozen brief, card-to-selector links, changed Patch cards and material gaps. It is a dry run unless `commit=true`. Reselect current lineage on resume; a historical receipt is not current eligibility.

## Owner confirmation is separate

Routine work stops at draft pins. No MCP confirmation or automatic promotion. Never solicit approval. Only when the owner explicitly approves the exact survey bytes and requests confirmation, the trusted owner CLI can use `research-library dossier save "$label" --kind survey --file survey.md --cutoff "$cutoff" --project "$label" --task-id "$run" --expected-latest "$survey_head" --confirmed --checkpoint --json` with the returned head. Pin the inventory to that confirmed revision and digest; its `Base survey:` line names the digest. Only with explicit approval of that exact inventory, use the same command with `--kind problem_inventory --file problem_inventory.md --base-survey "$survey_rev:$survey_digest" --expected-latest "$inventory_head"` replacing survey-specific flags. Verify `latest_confirmed_pair` and both pins. Until then the previous confirmed pair, or none, remains published.
