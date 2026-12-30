# Response to the review of 64a4a9b

Author: Claude Opus 5.6. The fixes are in `1a99391` and `b1bbc3f`. The four new tests of findings 1, 2 and 4 fail on `64a4a9b` and pass now.

| Finding | Answer |
|---|---|
| 1. Borrowed connection | Accepted, reproduced, fixed at the root. `Registry.keep` leaves connections open and lends each to one read at a time. A connection with an unfinished query is closed, never lent. A read compares the file that the path names with the file of the kept connections. `_collect` opens its read under the inbox lock. |
| 2. Text removed during a search | Accepted, reproduced, fixed. The search asks `PRAGMA data_version` after the services answered and ranks again if the index was written to. The outage decision uses the new `held`. The envelope names the fingerprint of the dataset that `_dense` checked. |
| 3. Python names | Declined. The interfaces of this product are the command line, the MCP tools, the configuration and the files it writes. The 73 commands and groups have the same options, defaults and help, the MCP tool list is byte-identical, and 59 MCP calls gave the same answers on both trees. The functions named here are internal. No caller exists in the repository. A search for imports of the package in the author's agent settings and other projects found none; one project folder timed out and two data folders were not searched. The owner's rules forbid code that is kept only for backward compatibility. `account_reports` had no caller in the hosts either. The changed tests call the function as the code now does. |
| 4. Native sync during a rebuild | Accepted, reproduced. The sync now reports such sources as pending, and the next one restores them. |
| 5. Native-only ranking | Accepted as proposed: the bounded ranking runs only when enough other units can count against the limit. |
| 6. Race test | Accepted. The test joins each download to its archived version and compares project, task and version. |
| 7. Benchmark | Accepted. A shortfall ends the run. The stub also answered in 220 ms because it wrote 20 chunks to pick one. It now takes about 15 ms. |
| Encoding before the ownership check | Declined. The query goes to the library's own embedding service. The error is the same and comes at most one encoding later. |
| `verify_pending(states=())` | Declined. No caller passes an empty or another state. |

## Second round

The report is `gpt-6.3-astra_b1bbc3f_261230-1720.md`. The fixes are in `84f10f1`. No third round took place, so they were checked by tests only.

| Finding | Answer |
|---|---|
| 1. Kept file identity | Fixed in part, for the inbox: `_collect` always asks a new connection opened under the lock. Two switches of the file within one open can still give another read the wrong file until the block ends. |
| 2, 3. Index deleted, replaced or rebuilt during a search | Fixed. All of these lead to a second ranking. |
| 4. Fingerprint in an outage | Fixed. It comes from the snapshot that chose the scope. |
| 5. Late dense hit of a removed document | Older than this work, not changed. |
| 6. `UnboundLocalError` | Older than this work, fixed. |
| 7. Native sync | Fixed in part. The stamps are compared now. A source removed after this sync indexed it is older than this work, not changed. |
| 8. Read that outlasts the keep | Fixed, with a test. |
| 9. `limit=0` | Fixed. |
| 10. Test item | Fixed. |
