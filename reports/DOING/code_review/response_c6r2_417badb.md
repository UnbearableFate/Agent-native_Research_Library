# Response to review cycle 6 round 2 (`claude-opus-5-5_417badb_261211-0803.md`)

No Medium or higher finding. Cycle 6 is exhausted, so these fixes are not re-reviewed. Offline suite and gates are in the commit message.

| ID | Fix | Test (each fails with its fix undone) |
| --- | --- | --- |
| 1 (Low) | `behind_destination` ignores destination labels that the transfer itself brings for the same paper. `fetch` asks a paper's versions in label order. `fetch` and `copy` report `default_version_not_newest`: every paper of the transfer whose newest created indexed version is not its highest arXiv label. The race cannot be prevented by the script; it is now visible in the report | `test_a_paper_read_in_two_versions_moves_with_its_highest_label_as_the_default`: a second `fetch` asks nothing and refuses nothing, `plan` lists nothing behind; a v1 created after v2 is reported. The ask order alone is not observable offline (both versions get the same second) |

Smaller observations:
- A note copied before is skipped by the chain guard, so a production revision does not block a later `copy` (`test_a_note_production_revised_does_not_stop_a_later_copy`).
- `plan` lists each source version's state in the destination (`to_fetch`, `there_but_<state>`, `indexed`, `indexed_other_bytes`) and the source papers whose identifiers are two destination papers (`identity_splits`). Against production now: 109 to fetch, `arxiv:1802.09568v2` already indexed with the same bytes, no splits, nothing behind.
- `main` prints the result before writing `--out`, and writes through a temporary file and `os.replace`.
- Docstring: the date key is (source, kind, detail). The run-guard message says a killed run never writes `finished`.
- `paper_map` uses `paper_map_one`.
- Not changed: one `upsert_paper` per paper on a re-run (short transactions); the fetch load on production's parse queue is stated to the owner; the run guard and `--out` in `main` and `fetch`'s `refused`/`failed` paths have no repository test.
