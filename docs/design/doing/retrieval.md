# Retrieval: paper vectors and a local lexical index

Status: implemented on `feature/retrieval-quality` (2026-12-23), not deployed. Measurements: [reports/R1.md](../../../reports/R1.md).

## Why

Before this design only parsed PDF chunks were searched well. On the production library of 2026-12-23, 5,315 of 6,535 papers had no full text and `search_local` could not find any of them, not even by exact title. RAGFlow's "lexical" leg added no recall: its first pass filters vector candidates by the text query and only reorders them, so a rare term that the vectors missed stayed missed. Native PDF passages were a separate corpus merged by rank, so they took half of the result slots with fragments of a few dozen characters.

## Ranking

Scores are never compared across rankings; only ranks are fused (reciprocal rank fusion, `k = 10`).

| Ranking | `level="passage"` | `level="paper"` |
| --- | --- | --- |
| Vector | RAGFlow, chunk vectors (vector weight only, passage instruction) | The same, reduced to papers, taken in turn with the title-and-abstract vectors (paper instruction) |
| Lexical | BM25 over chunk and native units | BM25 over paper, chunk and native units, reduced to papers |
| Text snapshots | Their own full-text index | The same, reduced to papers |

At paper level the two vector rankings are interleaved before fusion: a paper without full text can only be in the title-and-abstract one, and a paper whose evidence is in a passage may only be high in the other. Fusing four separate lists penalized every paper that had no full text.

BM25 takes at most that many units of any one source (the passage or match cap below), so that a long document cannot use up the ranking before papers are told apart. A native unit counts towards that bound, and towards the ranking's size, only once its page has been read and checked, so a damaged page never takes a readable one's place.

A passage result shows at most five passages of one paper; a paper result shows three. A paper found only by title and abstract has no `matches` and shows an excerpt of its abstract; `full_text_held` says whether there is a file to read.

`find_similar_papers` ranks by the cosine of the title-and-abstract vectors (documents, no instruction).

## The local index

`<home>/search/index.sqlite3` (`search_index.py`) is derived data outside the registry, so it needs no registry migration and is not backed up.

| Source | Key | Units | Stamp |
| --- | --- | --- | --- |
| `paper` | paper id | title and abstract; one vector | title and abstract |
| `chunk` | RAGFlow document id | parsed chunks with their page, text and section | chunk count and title |
| `native` | PDF digest | windows of at most 700 characters of each page | publication and title |

All units share one FTS5 table (title, section, body), so one BM25 ranking covers them. A version that RAGFlow holds as indexed is searched as its chunks, any other from the native text of its bytes; the native source goes once every version of those bytes is indexed. Its units carry the paper's title only when every version of the bytes has the same one, so that one paper's title never finds another's text. The section of a chunk is the heading in force where it starts, by the heuristics of `outline.py`; it is a navigation aid, not a citation.

A query names the sources its registry snapshot allows and reads the index in one snapshot of its own (row ids are reused after a delete). A stale source is therefore not served: chunks of a document that is no longer indexed are not eligible, and a native passage is served, and counts for its paper, only while its publication is the one the read path serves (checked again before the response).

Writers: the index job (chunks of the document it finished), the native extraction job, a native withdrawal, and `sync`, which the worker runs in bounded passes while idle and `search-index sync` runs in one go. A worker that does not run index jobs makes no RAGFlow or embedding call. A bounded pass counts attempts on documents and tries the ones that failed after the others. Chunks are listed only from a dataset verified as this library's (the same marker rule as indexing and search); nothing is created by a sync, and a dataset that is foreign or missing is skipped and reported without using up attempts. Vectors are written only if the runtime that made them is the one the work was selected for. Only the text the embedding service refuses for its length is cut shorter, so a paper's vector does not depend on its batch.

## Failure behaviour

A vector outage returns the lexical and snapshot rankings with a note, only when the local index holds something it would serve now (for native text: a readable passage of a current publication) in the requested scope; otherwise it is an error. `legs` reports each ranking and what it could not cover: documents without chunks, PDFs without text, papers without a row or a vector. Ownership errors, a drifted or unexpected embedding model, and a runtime that changes during a request are not outages: they never degrade, and a sync fails on them. `search-index sync` exits 1 when any part of it could not be brought in line, including native entries that failed or hold pages which failed their check (pages without text, as in a scan, are not failures).

## Decided against

* **Title or section text in the chunk vectors.** On the P3 corpus (6,155 chunks, exact nearest neighbours), a title prefix raised paper MRR of the vector ranking from 0.89 to 0.95 but lowered passage hit@10 from 0.92 to 0.89; after fusion with BM25 neither prefix gained anything (passage hit@10 0.92–0.93 against 0.93, evidence 0.76–0.80 against 0.80). Paper vectors already carry the title. Changing it would mean parsing and indexing every PDF again.
* **A second RAGFlow dataset for titles and abstracts.** It would take a parse job per paper; 6,535 vectors embed locally in minutes and a brute-force cosine over them takes milliseconds.
