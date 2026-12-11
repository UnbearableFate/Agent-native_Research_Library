# ADR 0006: RAGFlow's rerank window and the per-paper passage cap

**Status:** accepted after the P3 production-path benchmark (`reports/P3.md` §5).

**Context.** Each retrieval leg asks RAGFlow for `4 × top_k` candidates (at least 30). RAGFlow v1.1.0
answers any request above its rerank window of 64 with HTTP 200 and a nonzero `code` (102), so a
call with `top_k` above 16 failed *both* legs. Separately, passage-level results were limited to 3
passages per paper to keep results diverse, which cost exact-evidence recall: on the 25 judged
queries passage Recall@10 was 0.68 (cap 3), 0.80 (cap 5), 0.84 (cap 10); a cap sweep fitted on the
dev half and confirmed on the test half gave dev 0.54 → 0.62 → 0.69 and test 0.83 → 1.00 → 1.00 for
cap 3 / 5 / 7, at a cost of 4.7 → 3.6 distinct papers per top-10.

**Decision.** Candidates per leg are `min(100, max(30, 4 × top_k))`. The window is a *request* field
(`rerank_candidates_count`, default 64; the code-review round 3 pointed this out and a live probe
confirmed it: `page_size=100` with `rerank_candidates_count=100` returns 100 chunks, `page_size=200`
is refused because the API caps `page_size` at 100). The client therefore raises the window to
match whenever the depth exceeds 64, and leaves the default untouched otherwise, so `top_k` up to 16
behaves exactly as measured in `reports/P3.md`. (The first fix capped depth at 64 instead; that
shrank candidate depth for `top_k` 17–25 for no reason.) The passage-level cap is 5 per paper; paper-level
results keep 3 supporting matches per paper. Both are constants in `retrieval.py` and a caller may
pass `per_paper_cap`.

**Consequences.** Passages for one paper can crowd out others in a passage-level top-10 (3.6 papers on
average on the benchmark); callers wanting breadth use `level=paper` or `per_paper_cap=1..3`. The
evidence is 25 judged queries (13 dev / 12 test) from one corpus, so the change is small and
reversible. A RAGFlow upgrade must re-check the window (`ops`: run `scripts/bench_e2e.py`).
