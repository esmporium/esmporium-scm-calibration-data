# Plan: where this is up to

Last updated 2026-12-23. How to run it is in the [README](README.md); the esmporium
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
  a "could not download" table giving the full path of what failed (each failing
  file's URL, or the dataset id with its version when there is no URL), to paste
  into the ESGF Slack.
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
- **Deployed**: running on the server since 2026-12-21. Since 2026-12-22 the live
  clone is `/data/esmporium/esmporium-scm-calibration-data` (group `esmporium`),
  with the database in its `dbs/`; it is the only clone cron runs. Cron: the full
  search at 18:00 UTC (5am Melbourne in summer), downloads at 5 past every hour.
  `scripts/copy-db.sh` copies the database safely for anyone working on a copy.

## Where we are (2026-12-23)

- **Moved to the shared live clone** (2026-12-22, 05:23-05:31 UTC). The database
  was copied in at 05:23; the last few minutes of the old clone's writes (the start
  of the carbon-closure stage, and about 6 minutes of download records) were left
  behind and are redone. The old clone, `/data/azehrung/esmporium-scm-calibration-data`,
  no longer runs anything; it and its `old-before-move.sqlite` can be deleted once
  the live clone has shown it works.
- **The staged first search** was restarted in the live clone from stage 3 (TCRE),
  run 12, at 05:31 UTC on 2026-12-22, and goes on through stages 4-8 (ZEC and flat10
  CDR, carbon closure, energy balance, ERF, tas scenarios), each emailing. Stages 1
  (ECS) and 2 (TCR) were done before the move. The last stage records a complete full
  run, which the daily 5am search compares with (it skips a day the stages are still
  running). To check: `make status`, `uv run scm-data watch-search`.
- **Downloads**: at the move, run 10 (ECS, TCR, ZEC, flat10 CDR, and what TCRE had
  saved) had chosen 31,415 files, 376 GB; 3,508 files (31 GB) were downloaded, at
  about 3.8 MB/s per file, 8 at a time. Each finished stage adds to the queue. To
  check: `uv run scm-data watch-downloads`.
- **ECS so far** (run 10): 55 model-variants satisfied, 165 unsatisfied, 13
  ambiguous, 26 could not be checked. MRI-ESM2-0 is now in (its piControl header
  needs 135 range requests; the budget is now 1024).
- **Not checkable yet**:
  - every CMIP5 model: CMIP5 publishes its branch time without units (see "CMIP5
    branch time fixes", below);
  - GISS-E2-1-G r1i1p5f1 and GISS-E2-1-H r1i1p3f1: their piControl's only copy was
    on `esgf3.dkrz.de`, and DKRZ has moved CMIP6 to tape to make room for CMIP7 (see
    "Data only on DKRZ's tape", below).
- **Fixed on 2026-12-22**: a page of search results whose file lists an index would
  not give (`esgf-node.ornl.gov`) killed the TCRE stage; it is now skipped and the
  run marked incomplete, and the next run saves it.

## Next

1. **Send the emails from something other than a personal Gmail.** Today they go out
   from a personal Gmail account, whose app password is in the live clone's `.env`.
   Either:
   - create a project Gmail account for esmporium, with its own app password, and
     put that in the live `.env` (a quick change: `EMAIL_SENDER`, `SMTP_USERNAME`,
     `SMTP_PASSWORD`); or
   - ask UniMelb IT whether the server can send mail itself (an SMTP relay, or a
     local mail server allowed to send out). Then no password is needed at all
     (`SMTP_HOST` the relay, `SMTP_STARTTLS=false` only for a relay on localhost),
     and cron's `MAILTO` failure mails would work too, which they do not today.

   Until then, `EMAIL_SENDER="Some name <the gmail address>"` changes the name the
   inbox shows (the address itself can only be a confirmed Gmail alias). Going with
   it: a project account on the server to own the live clone and the crontab, so
   the live system is no one person's.

   **Decided 2026-12-23**: a project Gmail account (`esmporium.prod@gmail.com`) and a
   project account on the server, `esmporiumprod` (ssh with our own keys, or
   `sudo -iu`), so either of us can send email and stop any job. The steps
   are in [docs/project-account-plan.md](docs/project-account-plan.md).
2. **Tidy up after the move**: once the live clone has shown it works (a stage
   email from it, downloads counting up), delete the old clone
   `/data/azehrung/esmporium-scm-calibration-data`, with its `old-before-move.sqlite`.
   New server copies for development work on a copy of the live database (see the
   README).
3. **CMIP5 branch time fixes, in this repository (not esmporium)**. A CMIP5 header
   gives `branch_time` without units, so no branch point is placed and every CMIP5
   model waits on "time information" for ever. esmporium takes the fixes as an
   argument (`parent_fixes=`, a `ParentFixes`, on `enrich_by_id` and
   `build_header_facts_provider`), so they can live here: a table of CMIP5 models,
   each with its branch time's units (by the CMIP5 convention, the parent's time
   units, checked model by model), and a `ParentFixes` built from it and passed in.
   Each fix should say where it came from. CSIRO-Mk3.6.0 and INM-CM4 (whose headers
   do not name the parent's variant) belong in the same table.
4. **Data only on DKRZ's tape** (not started; don't implement yet). DKRZ removed
   CMIP6 data from its ESGF node (to tape) to make room for CMIP7, so data whose
   only copy was there is no longer served, e.g. GISS-E2-1-G r1i1p5f1 piControl. It
   is still in DKRZ's archive, CERA (<https://www.wdc-climate.de/ui>), which needs a
   login. A special strategy for it:
   1. dump the list of datasets only available from DKRZ (no other replica);
   2. find each in CERA;
   3. get their information and data from CERA instead. Always download the whole
      file: header reads are not a thing for data on tape, so time information is
      read from the downloaded copy (esmporium reads local copies first).

   This means building our own esmporium API facade for CERA, with authentication.
   Doable, and a good test of how injectable esmporium's API facades are.
5. **esmporium, to raise** (written up in `docs/esmporium-fixes.md` before they go):
   - A page whose file lists an index will not give kills the whole search (item
     15): it should count as that index not answering, so the next is asked.
   - Awkward headers: when a header needs more than a few dozen range requests,
     download the file and read it locally. Measured on MRI-ESM2-0's 958 MB
     piControl: 201 s for 135 requests, 103 s for the whole file, which ECS wants
     anyway.
   - Header reads hold SQLite's write lock through their HTTP requests (item 14,
     still open for the parent walk and enrichment).
6. **CSIRO-Mk3.6.0 and INM-CM4 (CMIP5)**: parents not found, because their headers do
   not name the parent's variant. esmporium ships a fix for `inmcm4`; check it matches
   the search index's spelling `INM-CM4` (and see 3).
7. **Later**: upstream what was built here first (solve snapshots and "what changed",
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
| `esgf.py` `search_requirement` | a page whose file lists fail is skipped, and the run marked incomplete | WORKAROUND(esmporium-15): the failure otherwise ends the whole search |
| `snapshots.py` `enrichment_cause` | tells node-down / header-too-large / CMIP5 apart | esmporium gives one status, `needs_enrichment`, for all three |
