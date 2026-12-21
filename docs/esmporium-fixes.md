# esmporium fixes this deployment needs

A hand-off from this repository (`esmporium-scm-calibration-data`, the daily search,
email and download deployment, PLAN step 19) to work in `esmporium` itself.

**For whoever picks these up in the esmporium repository:** each item says what is
wrong, where, how we know, what this repository does about it in the meantime, and
what a fix might look like. The suggested fixes are suggestions; esmporium's own
conventions (PLAN.md's per-PR rules, changelog fragments, numpydoc, `make checks`)
win. Breaking changes are fine: we pin esmporium to an exact commit and bump
deliberately, and our database can be wiped.

Everything below was checked against esmporium at **115123e** (head of PR #104,
`aux-fixes-18c`) on 2026-12-21. Line numbers are at that commit. Several items were
first found by CMIP-Output-Tracking's unmerged `use-case-download` branch
(`scripts/download-use-cases.py`), which has working workarounds for 1, 3, 4, 5, 6 and 9.

When a fix lands, tick it here, bump the pin in this repository's `pyproject.toml`,
and delete the matching workaround (each is marked `WORKAROUND(esmporium-N)` in our
code).

## Priority order

| # | What | Blocks us? | Priority |
|---|---|---|---|
| 1 | SQLite deadlock: file-access processor + search-health observer | worked around | **high**: a trap for every user |
| 3 | `find_parents_by_id` is all-or-nothing | worked around, slowly | **high** |
| 4 | `find_aux_by_id`'s default searcher saves no files | worked around | **high**: linked aux silently never downloads |
| 7 | GIVEN_UP re-queued; no retry wait or escalation | blocks step 4 (downloads) | **high, before downloads** |
| 2 | `search_and_track` cannot record file access | not needed for step 2 | medium |
| 5 | `SameModelGrid()` ranks nothing by default | worked around | medium |
| 6 | `HEADER_READ_BUDGET` too small for netCDF-4 | worked around | medium |
| 9 | health selector keeps asking dead indexes | worked around | medium |
| 8 | no solve snapshots / solve-to-solve diff | built here first | later: upstream once settled |
| 10 | the solve -> look up -> solve loop is re-written by every caller | built here first | later |

## 1. SQLite deadlock between the file-access processor and the search-health observer

- **Where:** `src/esmporium/db/file_access_to_database.py`, `build_result_processor_with_file_access`:
  `ingest_parsed_documents` (line 517) writes in the processor's session, then
  `record_solr_file_access` (line ~520) fires `type=File` requests and calls
  `api_call_observer` for each (line 528) *before* `session.commit()`. The usual
  observer, `record_search_api_calls` (`db/search_health.py:33`), opens its **own**
  session and commits, so it waits on the write lock its caller holds until SQLite's
  busy timeout gives up: `database is locked`. `find_parents_by_id` and
  `find_aux_by_id` hold a session open the same way while searching.
- **Evidence:** found 2026-12-18 by CMIP-Output-Tracking (`DeferredSearchHealth` in
  `scripts/download-use-cases.py` on branch `use-case-download`).
- **Our workaround:** buffer observer calls and write them after the processor commits.
- **Suggested fix:** commit (or flush and release) the dataset page before fetching
  files, or have the processor record its own API calls in its own session, or make
  the observer buffer by design. Worth an integration test with a real SQLite file
  and the real observer.

## 2. `search_and_track` cannot record file access

- **Where:** `src/esmporium/db/search_tracking.py`, `search_and_track` (line 926) always
  uses `build_tracking_result_processor_factory` (line 576), which calls
  `ingest_parsed_documents` only. No `File`/`DataAccess` rows, so nothing a tracked
  search finds can be planned for download without searching a second time.
- **Our workaround:** step 2 does not use `search_and_track`; the change we report is
  in solve results (see 8), not dataset versions.
- **Suggested fix:** a `with_file_access: bool` (or an injectable processor builder)
  on `search_and_track` / `build_tracking_result_processor_factory`.

## 3. `find_parents_by_id` is all-or-nothing

- **Where:** `src/esmporium/db/parents_to_database.py:1616` raises
  `NoParentFactsProviderError` if *any* version still has no parent facts after the
  provider ran (e.g. no data node would serve its header). The whole call fails, and
  the caller's session holds the rest uncommitted.
- **Evidence:** CMIP-Output-Tracking's `walk_parents` walks in chunks of 50, then one
  by one when a chunk fails.
- **Our workaround:** the same chunk-then-one-by-one walk.
- **Suggested fix:** return the versions without facts in the walk's result (as
  `find_aux_by_id` returns `none_found`) and record the rest; let the solve report
  them as `couldnt_answer`. Optionally a `strict=True` to keep today's behaviour.

## 4. `find_aux_by_id`'s default searcher saves datasets without their files

- **Where:** `src/esmporium/db/aux_to_database.py:305`, `_real_searcher` uses
  `build_result_processor(session)`, not `build_result_processor_with_file_access`.
  Linked `areacella`/`sftlf` versions then plan **zero** files in
  `plan_downloads_by_id`, silently.
- **Our workaround:** inject a `searcher` built on `build_result_processor_with_file_access`.
- **Suggested fix:** default to the file-access processor (the parent searcher already
  has `build_parent_searcher_with_file_access`), or add a twin builder.

## 5. `SameModelGrid()` ranks nothing by default

- **Where:** `src/esmporium/requirements/aux_linking.py:393`, `rank: AuxRankers = ()`.
  A model publishing `areacella` for every experiment (ACCESS-CM2: 84) ties and links
  none, so required aux makes the group unsatisfied and optional aux is just missing.
- **Our workaround:** `SameModelGrid(rank=(*CLOSEST_FIRST, *FIXED_FIRST, *NEWEST_VERSION))`,
  the ranking esmporium's own live test uses.
- **Suggested fix:** make that the default for `SameModelGrid` (and check `SameRun`).

## 6. `HEADER_READ_BUDGET` is too small for netCDF-4 written a step at a time

- **Where:** `src/esmporium/headers/sources.py:55`,
  `ReadBudget(max_requests=8, max_bytes=1024 * 1024)`.
- **Evidence:** 2026-12-18, CMIP6 ACCESS-CM2 `tas`: the 1pctCO2 file needed more than 8
  requests; a 449 MB piControl file needed 64-128 (188 requests and 12 MB over the
  whole enrichment, 137 s from CEDA).
- **Our workaround:** pass `ReadBudget(max_requests=128, max_bytes=8 MiB)` wherever a
  budget is accepted.
- **Suggested fix:** raise the default, or make the over-budget path retry once with a
  larger budget. Only a file which needs the requests spends them.

## 7. Download queue: GIVEN_UP is re-queued, and there is no retry policy

- **Where:** `src/esmporium/db/downloads_to_database.py`. `plan_downloads_by_id` skips
  only DONE (`_already_done`, line 496), and `queue_downloads` (line 563) sets every
  non-DONE row back to QUEUED, GIVEN_UP included. That contradicts
  `DownloadStatus.GIVEN_UP`'s docstring in `db/schema.py` ("a later run leaves this
  alone"). There is also no notion of "not before" (backoff) or of escalating a file
  which keeps failing transiently.
- **What we need** (the state machine agreed for this deployment):

  ```text
       search finds it
             |
             v
     +---> QUEUED ---- worker picks it up ---> RUNNING
     |       ^                                   |
     |       | wait over         +---------------+----------------+
     |       |                   v               v                v
     |   RETRY_WAIT <-- temporary failure      DONE      permanent failure
     |       |          (timeout, 403/429/503,           (404 on every mirror, 401,
     |       |           5xx, cut-off transfer)           size mismatch, bad checksum)
     |       | still failing after N tries over >= D days         |
     |       v                                                    v
     |   NEEDS_ATTENTION (= GIVEN_UP) <---------------------------+
     |       |
     +-------+-- search finds a new mirror or version, or a manual retry
  ```

  Only NEEDS_ATTENTION is reported to people as "failed to download".
- **Our plan if esmporium does not change:** a policy table of our own beside
  `Download` (`not_before`, escalation), and filtering the plan ourselves.
- **Suggested fix in esmporium:** (a) `plan_downloads_by_id(skip_given_up=True)` by
  default, re-planning a GIVEN_UP file only when its routes have changed since it gave
  up; (b) a `not_before` column on `Download` plus an injectable retry policy
  (`attempts`, first failure time -> next attempt time, or give up), applied in
  `record_result`. Our requirement is the behaviour, not where it lives.

## 8. No solve snapshots, so no "what became satisfied since yesterday"

- **Where:** search tracking (`SearchRunVersion`, `DatasetChange`) records dataset
  versions per run. PLAN.md's "Out of scope" names the primitive ("'Requirement became
  satisfiable' is the difference between `solve` at t1 and t2") but nothing stores a
  solve.
- **Our workaround:** this repository stores, per daily run, every group's status,
  reason and chosen version ids, and diffs consecutive runs. Once the shape has
  settled from real emails, it is a candidate to move into `esmporium.db`.

## 9. The search health selector keeps asking indexes which never answer

- **Where:** `src/esmporium/db/search_health.py:233`, `build_health_selector` orders by
  response time but still tries every host.
- **Evidence:** 2026-12-21, `esgf.ceda.ac.uk/esg-search` answers 404 and
  `esgf-data.dkrz.de` times out (also seen 2026-12-18, costing minutes per sub-search).
- **Our workaround:** skip a host which has failed at least 3 calls and succeeded on
  none (CMIP-Output-Tracking's `search_selector_for`).
- **Suggested fix:** the same rule, as an option on the health selector.

## 10. The resolve loop is re-implemented by every caller

`scripts/ecs_demo.py`, `scripts/covers_demo.py`, CMIP-Output-Tracking and this
repository all write the same loop: solve; if `find_parents_by_id_inputs`, walk
parents; if `find_aux_by_id_inputs`, link aux; if `enrich_by_id_inputs`, enrich;
solve again, trying each input once per run. A `resolve(engine, requirement, ...)` in
`esmporium.db` would be the natural home once ours has run at scale.
