# Plan: where this is up to

Last updated 2026-12-22. How to run it is in the [README](README.md); the esmporium
issues in detail are in [docs/esmporium-fixes.md](docs/esmporium-fixes.md).

## What this is

A daily job, on the server `esmporium`, that searches ESGF (CMIP5, CMIP6, CMIP7) for
the data simple climate model calibration needs, emails what is available, and
downloads it. Built on [esmporium](https://github.com/esmporium/esmporium), pinned to
an exact commit in `pyproject.toml`. It replaces CMIP-Output-Tracking, which is now
reference only.

Code goes laptop -> GitHub -> `git pull` on the server. The server does the
searching, emailing and downloading.

## Done

- **Use cases** (`src/local/use_cases.py`): ECS, TCR, TCRE (flat10, 1pct), ZEC
  (flat10, 1pct, bell), flat10 CDR, carbon closure, energy balance and tas anomalies
  in scenarios, ERF (transient, timeslice). Each is an esmporium requirement; which
  email table and column it counts in is declared beside it.
- **Daily search** (`scm-data search`): searches ESGF for every use case, then runs
  the resolve rounds (parents back to the control, cell areas, time information from
  file headers) until nothing more can be learnt, and records each model-variant's
  verdict.
- **The email**: what changed since the last comparable run; one table per group of
  use cases (Total, then a total per era, then models, CMIP7 first); every use-case
  column shown even at zero; a "could not check" table saying why (parent not found,
  data node not serving the file, header too large, CMIP5 branch time without units);
  a "could not download" table.
- **Download worker** (`scm-data download`, hourly from cron, behind a lock): follows
  the latest finished run, downloads what it needs into
  `/data/esmporium/data/cmip{5,6,7}-scratch`, 8 files at once and at most 4 from one
  data node, learning which nodes are healthy (re-read every 30 minutes). Failed
  files wait 1 h, 6 h, 1 day, then 3 days, and are listed in the email only after 5
  rounds over 3 days.
- **Staged first search** (`scripts/run-stages.sh`): builds the first full search up
  a few use cases at a time, emailing after each stage, so downloads start early.
  `FROM_STAGE=N` starts part way through.
- **Watching it** (rich): `scm-data watch-search` (stage, step and a bar for it,
  each use case's latest counts) and `scm-data watch-downloads` (the queue, per era,
  and a bar per dataset under way). Both only read: the search writes a small
  progress file beside the database, and the worker's file states and `.part` files
  are in the database and on disk. The search's milestones alone go to
  `logs/search-summary-YYYY-MM.log`.
- **Deployed**: running on the server since 2026-12-21. Cron: the full search at
  18:00 UTC (5am Melbourne in summer), downloads at 5 past every hour.

## Where we are (2026-12-22)

- The staged first search is running. Stage 1 (ECS) has emailed; downloads follow.
- MRI-ESM2-0 was missing from ECS because its piControl header needs 135 range
  requests and we allowed 128. Fixed: the budget is now 1024.
- GISS-E2-1-G r1i1p5f1 and GISS-E2-1-H r1i1p3f1 are missing because their piControl
  is only on `esgf3.dkrz.de`, which answers HTTP 502 to every file request. Nothing
  to fix here; they are retried every run.
- Every CMIP5 model is in "could not check": CMIP5 publishes its branch time
  without units, and esmporium will not guess them (to raise upstream, below).

## Next

1. **Move the live database to a shared place** (see the README), so a second clone
   on the server can read it, and development works on a copy.
2. **esmporium, to raise** (written up in `docs/esmporium-fixes.md` before they go):
   - CMIP5 branch time units: an opt-in assumption that a CMIP5 `branch_time` is in
     the parent's time units (the CMIP5 convention), so CMIP5 is checked, degraded,
     rather than never.
   - Awkward headers: when a header needs more than a few dozen range requests,
     download the file and read it locally. Measured on MRI-ESM2-0's 958 MB
     piControl: 201 s for 135 requests, 103 s for the whole file, which ECS wants
     anyway.
   - Header reads hold SQLite's write lock through their HTTP requests (item 14,
     still open for the parent walk and enrichment).
3. **CSIRO-Mk3.6.0 and INM-CM4 (CMIP5)**: parents not found, because their headers do
   not name the parent's variant. esmporium ships a fix for `inmcm4`; check it matches
   the search index's spelling `INM-CM4`.
4. **Later**: upstream what was built here first (solve snapshots and "what changed",
   the resolve loop, the download retry policy), once they have settled.

## esmporium: what was fixed upstream

The pin is `a219ba6` (step 19 of esmporium's stacked PRs, #111). Numbers are the
items in `docs/esmporium-fixes.md`.

| # | Problem | Fixed upstream by |
|---|---|---|
| 1 | SQLite deadlock between the file-access processor and the search-health recorder | 19a, 19g |
| 3 | `find_parents_by_id` failed the whole walk for one unreadable version | unreadable versions set aside (partly: other failures still fail the walk) |
| 4 | `find_aux_by_id`'s default searcher saved datasets without their files | 19 series |
| 5 | `SameModelGrid()` ranked nothing by default | default ranking added |
| 9 | search health kept asking indexes which never answer | failing indexes skipped |
| 12 | the parent search found nothing for CMIP7 | CMIP7 goes to ESGF-NG only |
| 14 | the file-access processor held the write lock through HTTP (killed the first two full searches) | 19g: fetch first, then write once; a failed page saves nothing |

## This repository: workarounds and additions

Workarounds are marked `WORKAROUND(esmporium-N)` in the code; when esmporium fixes
N, bump the pin and delete the workaround.

| Where | What | Why |
|---|---|---|
| `esgf.py` `HEADER_BUDGET` | 1024 requests / 128 MiB per header (esmporium: 8 / 1 MiB) | WORKAROUND(esmporium-6): netCDF-4 written a step at a time scatters its header |
| `database.py` `BUSY_TIMEOUT_MS` | wait up to an hour for SQLite's write lock (esmporium: 5 minutes) | header reads still hold the lock through HTTP (item 14) |
| `esgf.py` `walk_parents` | parent walks in chunks of 50, a failed chunk one by one | item 3 is only partly fixed; costs nothing when nothing fails |
| `esgf.py` `AUX_LINKER` | adds `LowestVariantFirst` after esmporium's ranking | candidates from several variants of one grid would otherwise tie |
| `esgf.py` `header_readers` | header reads 8 at a time (at most 2 per data node) | esmporium reads one at a time unless given an executor |
| `downloading.py` | retry waits, escalation, follow-the-latest-run | WORKAROUND(esmporium-7): no retry policy upstream |
| `snapshots.py` | each run's verdict per model-variant, compared run to run | WORKAROUND(esmporium-8): esmporium diffs datasets, not solves |
| `pipeline.py` `resolve` | the solve -> look up -> solve loop, each input tried at most twice a run | item 10: every caller writes this loop |
| `snapshots.py` `enrichment_cause` | tells node-down / header-too-large / CMIP5 apart | esmporium gives one status, `needs_enrichment`, for all three |
