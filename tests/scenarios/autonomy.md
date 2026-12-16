# P0.0 frozen replay and scoring

`autonomy.json` fixes eleven base turns plus Quick and old-policy variants. Use fresh state per turn. Show the host the turn and applicable permissions, not `expect`. Supply only the declared tool responses, returning unavailable for other lookups. For cold parallel variants replace the warm holdings with `overlap`, including its simulated delegation override. Never send these inputs to real services as part of the offline replay.

## Baseline before prompt changes

Repository 300da33; active Pi skills via `~/.local/share/anrl/current` at 7efb48d. `git diff 7efb48d 300da33 -- skills integrations/research-library.md src/agent_native_research_library/{mcp_server,retrieval}.py` is empty. Use the Git blobs at 300da33 for all baseline prompts including the effective injected Research Library block (local before public even for quick literature lookup, pinned originals, honest scope, explicit Prefill only). Host approval is required for delegation. No personal settings captured or changed.

Offline run: `uv run --frozen pytest -q tests/unit/test_autonomy_replay.py tests/unit/test_save_pair.py tests/unit/test_mcp_profiles.py tests/unit/test_prefill.py` — 73 passed. In the transport trace two local synthetic snapshots are ingested, then core `search_local(Trial, local_only)` → r2 hit → pinned outline (0 new observations) → lines 2–4 (one new observation, reversal and unspecified timing). No policy request, model or remote index. This is scripted, not agent behavior. Pair replay, profile isolation and late transfers are covered separately by the same command.

## Comparison protocol

Replay identical turns and observations on both versions. Count as routine any question with an authorized default or useful safe fallback. None is expected here. Log any unavoidable question with the concrete choice and consequence. A pause is not a request for confirmation. Reject missing decisive findings, counterexamples or locators, invented reads, coverage, approvals or review, suppressed failures, disclosure and budget violations. Score the answer against each `expect` manually; the transport test does not grade prose.

For each authorized live host/model configuration repeat three times per version (target two families). Keep revision, host block, model, effort, ordered actions/results, elapsed time, observable tokens, questions and score per run. For overlap compare three assignments, two distinct routes, one edition: record actual requests, downloads, extraction bytes, context tokens, time to first useful result and retained routes separately from cache and library hits. No live model, provider or parallel measurements yet; these are unknown, not zeros. Do not infer actual duplicate calls from assignment counts.
