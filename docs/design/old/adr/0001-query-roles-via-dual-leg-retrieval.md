# ADR 0001: SPECTER3 query/document roles via dual-leg retrieval

**Status:** accepted (2026-12-09). SPECTER3-base is asymmetric: queries need
`Instruct: <task>\nQuery: <q>`, documents are raw. RAGFlow v1.1.0's OpenAI-compatible driver sends
queries identically to documents (no role flag, no prefix hook), so a naive setup would encode
queries without the instruction.

**Decision:** the library wrapper issues two RAGFlow retrievals per search: a *dense* leg whose
question is the already-prefixed instruction text (lexical weight 0; the adapter encodes it as a
raw document, which is identical to a proper query encoding — verified cos 1.0) and a *lexical* leg
with the raw query (weight 1), fused with RRF (k=60). No RAGFlow fork. The adapter still exposes
typed roles (`document|query_passage|query_paper`) for direct use and tests. A failed leg is reported
in `legs`; both failing is an error.

**Consequences:** two calls per search; dense/lexical provenance per hit; instruction text is part
of the index fingerprint (`INSTRUCTION_VERSION`).
