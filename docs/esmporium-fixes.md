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

## Status (2026-12-21)

Opened in esmporium as a stack on #104. See esmporium's
`docs/further-background/deployment-fixes-19.md` for what each one does.

| # | esmporium PR | State |
|---|---|---|
| 1 | [#109](https://github.com/esmporium/esmporium/pull/109) 19a | open. Wider than described here: every search request now waits until the caller's transaction is committed (aux and parent lookups too). Still open: the header-read health recorder has the same problem, though nothing passes it into a parent lookup today |
| 3 | [#105](https://github.com/esmporium/esmporium/pull/105) 19b | open. Unreadable versions are listed in `without_facts`; a missing header reader still raises |
| 4 | [#106](https://github.com/esmporium/esmporium/pull/106) 19c | open |
| 5 | [#107](https://github.com/esmporium/esmporium/pull/107) 19d | open |
| 9 | [#108](https://github.com/esmporium/esmporium/pull/108) 19e | open. Skips an index after 3 failed calls and no success in the last day; both are settings |
| 6 | not opened | **we owe evidence**: measured on the cited ACCESS-CM2 files, a header took 1 request and header + time bounds 7-11, within today's 8/32. Which read actually ran out? |
| 7 | not for esmporium yet | **built here first** (decided 2026-12-21): our own retry/escalation policy beside esmporium's `Download` table. Moved upstream later only if it proves general. The one esmporium behaviour it has to work around is GIVEN_UP being re-queued by `queue_downloads`. |
| 12 | esmporium branch `cmip7-stac-only-19f` (on 19e, not yet committed) | fixed there: NCI's Solr index was in the CMIP7 pool and answered fast and empty, so the health selector ranked it first and the parent search read its empty answer as "not on ESGF"; the CMIP7 pool is now ESGF-NG only. **Our workaround until we pin to it:** our selector sends CMIP7 queries to `search.east`/`search.west` only. With it, CMIP7 ACCESS-ESM1-6 TCR and ECS are satisfied (2026-12-21) |
| 13 | not opened | low: a stored AMBIGUOUS aux link is not asked about again, so a better linker never gets to re-link it |
| 10 | here | our resolve loop now allows each lookup twice per run (`TRIES_PER_RUN`): enrichment can write a `global_attributes` parent row that outranks a walk's `search_record` row, so a version needs walking again, and the new link's branch point needs enriching again |
| 2, 8, 11 | not opened | still to do |

## Priority order

| # | What | Blocks us? | Priority |
|---|---|---|---|
| 1 | SQLite deadlock: file-access processor + search-health observer | worked around | **high**: a trap for every user |
| 14 | file-access processor holds the write lock through its HTTP requests | worked around | **high**: parallel searches die with "database is locked" |
| 3 | `find_parents_by_id` is all-or-nothing | worked around, slowly | **high** |
| 4 | `find_aux_by_id`'s default searcher saves no files | worked around | **high**: linked aux silently never downloads |
| 7 | GIVEN_UP re-queued; no retry wait or escalation | built in this repository (step 4) | here, not esmporium, for now |
| 2 | `search_and_track` cannot record file access | not needed for step 2 | medium |
| 5 | `SameModelGrid()` ranks nothing by default | worked around | medium |
| 6 | `HEADER_READ_BUDGET` too small for netCDF-4 | worked around | medium |
| 9 | health selector keeps asking dead indexes | worked around | medium |
| 8 | no solve snapshots / solve-to-solve diff | built here first | later: upstream once settled |
| 10 | the solve -> look up -> solve loop is re-written by every caller | built here first | later |
| 11 | noisy INFO log when a search record repeats itself | logger quietened | low |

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

## 11. A noisy INFO log line for every unchanged search record

- **Where:** `esmporium.db.results_to_database` logs, at INFO, lines like "The search
  record of dataset version 789 now says no_time_axis, where an earlier one said
  no_time_axis" -- the same value on both sides, once per dataset per search. Seen on
  2026-12-21 searching CMIP6 MIROC6; dozens of lines per small search.
- **Our workaround:** that logger is set to WARNING.
- **Suggested fix:** only log when the value actually changed (or at DEBUG).

## 12. The parent search finds nothing for CMIP7, so every CMIP7 lineage fails

- **What happens:** `find_parents_by_id` on CMIP7
  `ACCESS-ESM1-6.1pctCO2.r1i1p1f1.glb.mon.tas.tavg-h2m-hxy-u.g115` reads the parent
  from the search record correctly (CMIP7, ACCESS-ESM1-6, piControl, r1i1p1f1), then
  raises `ParentResolutionError`: "declares parent (CMIP7 ACCESS-ESM1-6 piControl
  r1i1p1f1) but the search index publishes no datasets for it", and records the
  parent info as `not_on_esgf`. In a longer run, the same thing was recorded as
  `variable_not_published`.
- **But ESGF has it:** `search(requirement(tree=leaf(Query(variable="tas"), "tas"),
  where=Query(project="CMIP7", model="ACCESS-ESM1-6", experiment="piControl"), ...))`
  returns 14 datasets, including `...piControl.r1i1p1f1.glb.mon.tas.tavg-h2m-hxy-u.g115`
  (2026-12-21, both STAC mirrors). Same for `esm-piControl`.
- **Consequence:** every CMIP7 requirement with `Ancestors` (ECS, TCR, TCRE, ZEC,
  scenario anomalies) is unsatisfied for every CMIP7 model, and nothing CMIP7 is
  downloaded for them. CMIP6 lineages resolve fine in the same runs. (CMIP-Output-
  Tracking's CMIP7 Gregory walk worked on 2026-11-10, so this may be a regression, or
  a change on the STAC side.)
- **Reproduce** (about 2 minutes, fresh database), from this repository:

  ```sh
  DB_PATH=/tmp/c7/c7.sqlite uv run scm-data search --use-case tcr \
      --model ACCESS-ESM1-6 --project CMIP7
  sqlite3 /tmp/c7/c7.sqlite "select dataset_version_id, resolution, parent_experiment \
      from datasetversionparentinfo"
  ```

  This uses `build_parent_searcher_with_file_access` with a health selector (see
  `src/local/esgf.py`, `walk_parents`). Worth checking whether the default searcher and
  selector reproduce it too, and what query the parent search actually sends for CMIP7
  (facet names, `parent_activity`, `variant_label` vs CMIP7's own spelling).

## 13. A stored AMBIGUOUS aux link is never asked about again

- **What happens:** once `find_aux_by_id` records an `AMBIGUOUS` link, later solves
  report the group as ambiguous without putting it back in `find_aux_by_id_inputs`,
  so improving the linker (e.g. a better ranking) never re-links it.
  `find_aux_by_id` itself would re-evaluate it (only `FOUND` links are skipped without
  `relink`); it is just never asked.
- **Our workaround:** none needed yet. Our server database starts fresh with the
  better linker. A database kept across a linker change would need a manual relink.

## 14. The file-access processor holds SQLite's write lock through its HTTP requests

- **What happens:** `build_result_processor_with_file_access` ingests a page of results
  (taking the write lock, `BEGIN IMMEDIATE`) and then, in the same transaction, fetches
  every dataset's file list over HTTP before committing. For a large page that is
  minutes. `search(..., max_workers=4)` runs several of these at once, so the others
  wait on the lock, and after `busy_timeout` (five minutes by default) fail with
  `sqlite3.OperationalError: database is locked`, killing the whole search.
  Seen 2026-12-21 on the server: both full searches died this way, after 31 and 17
  minutes. The three-model local runs never hit it (small pages).
  `find_parents_by_id`, `find_aux_by_id` and `enrich_by_id` take a caller's session and
  hold the lock through their HTTP the same way, which blocks any other process
  (here, the download worker) for as long.
- **Fix wanted:** fetch the file lists (and, in the lookups, headers and parent
  searches) *before* opening the write transaction, then write in one short one.
  Agreed design for the file-access processor (2026-12-22):

  Two kinds of id, kept apart below. The **ESGF id** is the string ESGF assigns,
  `<instance_id>|<data_node>`, e.g.
  `CMIP6.CMIP.MIROC.MIROC6.piControl.r1i1p1f1.Amon.tas.gn.v20181212|esgf-data02.diasjp.net`
  (one per copy of a dataset version): `doc.esgf_doc_id` and `file_doc.dataset_id`
  in the pseudocode. The **row id** is our database's integer key for a
  `DatasetVersion`, assigned when the row is saved: `row` / `rows` in the
  pseudocode. Matching is by ESGF id; row ids appear only in step 3.

  How files are matched now: a Solr File document's `dataset_id` is exactly the
  dataset document's `id` (`<instance_id>|<data_node>`, kept as
  `ParsedDocument.esgf_doc_id`), and requests are narrowed by the facade's
  `file_attribution_facets` (CMIP5: `variable`; CMIP6/7: none). The database row id
  enters only through `SolrFileBatch.dataset_version_id_by_dataset_id`, the one reason
  ingest must come first. `IngestedDocument.versions[i]` is guaranteed to be the row
  of `parsed.datasets[i]`, so positions can stand in for row ids until after ingest.

  ```python
  # slot = (attribution key, ESGF dataset id); attribution key = the values of
  # facade.file_attribution_facets, so nothing here names a facet.

  # 1. plan, no database
  positions_by_slot = defaultdict(list)        # slot -> [(doc_index, dataset_index)]
  for d, doc in enumerate(parsed_docs):
      for i, facets in enumerate(doc.datasets):
          key = tuple((f, getattr(facets, f)) for f in facade.file_attribution_facets)
          positions_by_slot[(key, doc.esgf_doc_id)].append((d, i))
  batches = one request per attribution key (chunked by batch_size), as today

  # 2. fetch, no database, nothing written
  answers = []
  for batch in batches:
      for page in all_pages(batch.request):    # any failure raises: save nothing
          for file_doc in page:
              answers.append(((batch.key, file_doc.dataset_id), file_doc))

  # 3. write, one short transaction
  ingested = ingest_parsed_documents(session, parsed_docs)
  row_by_slot = {}
  for slot, positions in positions_by_slot.items():
      rows = {flushed_id(ingested[d].versions[i]) for d, i in positions}
      if len(rows) > 1:
          raise AmbiguousFileAttributionError(...)   # facets too few; rolls back
      row_by_slot[slot] = rows.pop()
  for slot, file_doc in answers:
      if slot in row_by_slot:                  # else: unasked-for, skip as today
          save_data_access_payload(session, row_by_slot[slot], file_doc.payload)
  session.commit()
  ```

  - A file request failing part way: **save nothing** for that page (decided
    2026-12-22). A dataset with a partial file list is worse than one not yet known;
    the next search tries again.
  - Keep `facade.file_search_api()` as the up-front check, batch size, and paging.
  - Tests: a CMIP5 page with several variables under one ESGF id; a fake facade
    whose `file_attribution_facets` is `()` on a CMIP5-shaped document must raise
    `AmbiguousFileAttributionError`; a failure on a later page writes nothing; a
    repeated document on one page is fine (same row).
  - The lookups (`find_parents_by_id`, `find_aux_by_id`, `enrich_by_id`) want the same
    shape: gather over the network first, write once.
  - Separately: plain reads should not take `BEGIN IMMEDIATE`, so a reader never
    waits on, or blocks, the writer.
- **Our workaround:** `SEARCH_WRITE_LOCK` in `src/local/esgf.py` serialises our
  processor; `BUSY_TIMEOUT_MS` in `src/local/database.py` raises the busy timeout to an
  hour so the download worker can wait out a long parent walk.
