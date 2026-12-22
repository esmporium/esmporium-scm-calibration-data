# ESMporium SCM Calibration Data

Calibration data for simple climate models derived from Earth System Model output.
<!---

We recommend having a status line in your repo to tell anyone who stumbles
on your repository where you're up to. Some suggested options:

- prototype: the project is just starting up and the code is all prototype
- development: the project is actively being worked on
- finished: the project has achieved what it wanted and is no longer being
  worked on, we won't reply to any issues
- dormant: the project is no longer worked on but we might come back to it, if
  you have questions, feel free to raise an issue
- abandoned: this project is no longer worked on and we won't reply to any
  issues

-->

## Status

- development: running on the server daily, and actively being worked on. What is
  done, where it is up to and what comes next: [PLAN.md](PLAN.md).

## What this does

Every day, searches ESGF (CMIP5, CMIP6 and CMIP7) for the data our simple climate
model calibration needs, emails what is available, and downloads it. It is a
deployment of [esmporium](https://github.com/esmporium/esmporium), pinned to an
exact commit in `pyproject.toml`; it replaces CMIP-Output-Tracking for this purpose.

Searching and downloading are **decoupled**:

- the **daily search** (cron) searches, solves each requirement, records which
  model-variants satisfy it, queues what is new for download and sends one email. It
  never waits on a download;
- the **download worker** (cron, hourly, behind a lock) works through the queue and
  records every file's outcome. It never sends email;
- the **report** can be rebuilt from the database alone, without searching, which is
  how the email's formatting is iterated on.

The email has three parts: what changed since yesterday at the top, one table per
group of use cases in the middle (rows are models, CMIP7 first, then CMIP6, then
CMIP5; a `Total` row first; each cell the number of variants satisfying, after search
rather than after download), and at the bottom the model-variants which satisfy the
requirements but could not be downloaded and need a person to look at them.

What is searched for, and which table each use case is counted in, is all in
[`src/local/use_cases.py`](src/local/use_cases.py).

Build status:

- [x] scaffold: esmporium pin, use cases, settings, email
- [x] daily search, solve snapshots and the email (first draft of the layout)
- [x] download worker and its retry policy
- [x] running on the server (see below)
- [ ] progress views in the terminal; the live database in a shared place (see [PLAN.md](PLAN.md))

## Usage

```sh
make virtual-environment
cp .env.example .env    # then fill it in: mail settings, recipients, paths
uv run scm-data --help
```

| command | what it does |
| --- | --- |
| `make use-cases` | list every table and use case, and the searches each compiles to (offline) |
| `make init-db` | create the database and migrate it to esmporium's schema |
| `make test-email` | send a sample email to the **first** recipient only (`--all` for everyone, `--to` to override, `--dry-run` to print) |
| `uv run scm-data search` | search ESGF, resolve, and record what every use case concluded; `--model`, `--project` and `--use-case` narrow it for a quick run, `--no-search` re-solves what the database holds, `--send` emails the report |
| `uv run scm-data report` | rebuild the email for the latest run (or `--run N`) from the database alone, no network: print it, `--html PATH` to view in a browser, `--send` to email it |
| `make status` | recent runs, download progress and disk space, once (read-only) |
| `uv run scm-data watch-search` | live view of a search: stage, use cases searched, the resolve round and a bar for its step, each use case's latest counts, recent milestones |
| `uv run scm-data watch-downloads` | live view of the downloads: the queue (bytes and files, per era) and a bar for each dataset being downloaded |
| `make test` | run the tests |

Both watch views only read: Ctrl+C leaves the view and stops nothing. `--once`
prints one snapshot (e.g. to paste), `--interval` sets the refresh (3 s). For a
plain record of the search's milestones (stages, rounds, results, errors), without
the per-batch noise of the full log:

```sh
tail -f logs/search-summary-$(date +%Y-%m).log
```

A narrowed run (e.g. `--model MIROC6`) is only ever compared with earlier runs
narrowed the same way, so a quick test never reports every other model as lost.
Each run also writes every use case's full explanation, round by round, to
`dbs/explanations/<time>/`, which is where to look to see why one model-variant is
or is not satisfied.

`.env` is git-ignored and must stay that way. For Gmail, `SMTP_PASSWORD` is an app
password (16 characters, no spaces); the values from CMIP-Output-Tracking's `.env`
can be copied across.

## Running it on the server

On the server `esmporium`, the layout is:

| Where | What |
| --- | --- |
| `/data/esmporium/esmporium-scm-calibration-data` | **the live clone**: the only one cron runs, the only one that downloads |
| `/data/esmporium/esmporium-scm-calibration-data/dbs/scm-calibration-data.sqlite` | **the live database** (the default `DB_PATH`); `explanations/`, `search-progress.json` and `download.lock` sit beside it |
| `/data/esmporium/esmporium-scm-calibration-data/logs/` | the live logs, `search-summary-YYYY-MM.log` among them |
| `/data/esmporium/data/cmip{5,6,7}-scratch` | the downloaded data |
| `/data/<user>/esmporium-scm-calibration-data` | each person's development clone, working on a **copy** of the database |

`/data/esmporium` belongs to the group `esmporium` (setgid), so whatever is created
under it is readable by everyone in the group. Everything reaches the server by
`git pull`, except two things which never do: each clone's `.env` (git-ignored; the
live one holds the mail password) and the crontab.

### Setting up the live clone

```sh
# 1. Get the code, and the environment (uv installs Python 3.13 by itself).
cd /data/esmporium
git clone https://github.com/esmporium/esmporium-scm-calibration-data.git
cd esmporium-scm-calibration-data
uv sync

# 2. Settings: copy .env.example and fill in the mail settings and recipients, plus
#    where downloads go (DB_PATH stays unset: the database is dbs/ in this clone):
#      DOWNLOAD_ROOT_CMIP5=/data/esmporium/data/cmip5-scratch
#      DOWNLOAD_ROOT_CMIP6=/data/esmporium/data/cmip6-scratch
#      DOWNLOAD_ROOT_CMIP7=/data/esmporium/data/cmip7-scratch
cp .env.example .env
chmod 600 .env                      # it holds the mail password: only its owner reads it
$EDITOR .env
make test-email                     # arrives in the first recipient's inbox only

# 3. The first full search, by hand, under tmux (it can take many hours; losing the
#    ssh session must not kill it). Built up in stages, a few use cases at a time,
#    each stage emailing its report, so the first email (and downloads) come early.
#    FROM_STAGE=N starts part way through. Logs to logs/search-YYYY-MM.log.
tmux new -s stages -d "scripts/run-stages.sh --all"

# 4. Downloads: how much there is, then start a worker (cron keeps one going after).
df -h /data
uv run scm-data download --dry-run
tmux new -s download -d "scripts/run-download.sh"

# 5. Schedule them (`crontab -e`). The server's clock is UTC: 18:00 UTC is 5am AEDT
#    (summer) and 4am AEST (winter), so the email is in by the start of the day.
#    MAILTO is who cron tells when a job fails (the server cannot send mail yet).
MAILTO=<your address>
0 18 * * * /data/esmporium/esmporium-scm-calibration-data/scripts/run-search.sh --all
5 * * * * /data/esmporium/esmporium-scm-calibration-data/scripts/run-download.sh
```

`run-search.sh` skips a day if the previous search (or `run-stages.sh`) is still
running, and the download worker exits at once if another is running, so an hourly
entry just keeps one worker going. Logs go to `logs/`; a search with `--send` that
fails emails its error to the first recipient. Without `--all`, the email goes to the
first recipient only.

If a download fails, it waits (1 hour, 6 hours, 1 day, then 3 days between tries).
Only after 5 failed rounds over at least 3 days, or straight away for a failure
retrying cannot fix (gone from every mirror, needs credentials, wrong size), is it
listed in the email as needing attention. `uv run scm-data download-retry` clears
that, so the next worker tries everything again.

To update the live clone: test in a development clone, push, then
`cd /data/esmporium/esmporium-scm-calibration-data && git pull`. A running search
or worker carries on with the code it started with.

### Sharing the live clone

Everyone in the group `esmporium` can run the live clone (search, download, watch,
report), each picking up where the last run left off, because:

- **Python lives in a shared place**, `/data/esmporium/uv/python`, not in one
  person's home: a venv's `python` uses the installation it was made from.
  Everyone, and the crontab, sets `UV_PYTHON_INSTALL_DIR=/data/esmporium/uv/python`.
- **Files stay group-writable, set on the directories, not on anyone's umask**: the
  clone's directories (and `/data/esmporium/uv`) have the setgid bit, so new files
  belong to the group, and a default ACL (`setfacl -d -m g:esmporium:rwX`), so new
  files are group-writable whoever creates them. The git repository is
  `core.sharedRepository=group`. `.env` and `.env.secret` are left out of the ACL.
- **Settings are group-readable, the password is not**: `.env` (folders,
  recipients, sender) is `chmod 640`; `SMTP_PASSWORD` is in `.env.secret`
  (`chmod 600`), its owner's alone. Someone who cannot read it runs everything
  except `--send`; the owner (or cron) sends: `uv run scm-data report --send --all`.

Only one search runs at a time (`logs/search.lock`) and one download worker
(`dbs/download.lock`), whoever starts them.

### Development clones

Only **one** clone, the live one, runs the cron jobs and downloads: two clones
searching or downloading would duplicate every download. Anyone else clones into
their own `/data/<user>/` and works on a copy of the database, taken safely at any
time (even while a search writes) with SQLite's backup:

```sh
git clone https://github.com/esmporium/esmporium-scm-calibration-data.git
cd esmporium-scm-calibration-data && uv sync && cp .env.example .env
scripts/copy-db.sh \
    /data/esmporium/esmporium-scm-calibration-data/dbs/scm-calibration-data.sqlite \
    dbs/scm-calibration-data.sqlite
```

`copy-db.sh` also copies the explanations folder, and refuses to overwrite: delete
the old copy first to take a fresh one. A development `.env`:

- **no `DOWNLOAD_ROOT_CMIPx` lines**: without them the download command refuses to
  start, so nothing can write into the shared scratch folders;
- **no mail password**: run without `--send`; `uv run scm-data report` prints the
  email (`--html email.html` to view it in a browser). To test sending, use your own
  app password and put your own address first in `EMAIL_RECIPIENTS`.

To watch the live system from a development clone (read-only, stops nothing):

```sh
DB_PATH=/data/esmporium/esmporium-scm-calibration-data/dbs/scm-calibration-data.sqlite \
    uv run scm-data watch-downloads          # or watch-search, or status
tail -f /data/esmporium/esmporium-scm-calibration-data/logs/search-summary-$(date +%Y-%m).log
```

**`.env` belongs to its clone.** It is git-ignored and never shared. The live one is
its owner's (`chmod 600`), and the daily email goes out from that person's mail
account. For a system several people run, a project account on the server (owning
the live clone and the crontab) and a project mail account with its own app password
would be better than a person's.

## Installation

We do all our environment management using [uv](https://docs.astral.sh/uv/).
To get started, you will need to make sure that uv is installed
([instructions here](https://docs.astral.sh/uv/getting-started/installation/),
we found that using uv's standalone installer was best on a Mac).

To create the virtual environment, run

```sh
uv sync
uv run pre-commit install
```

These steps are also captured in the `Makefile` so if you want a single
command, you can instead simply run `make virtual-enviroment`.

Having installed your virtual environment, you can now run commands in your
virtual environment using

```sh
uv run <command>
```

For example, to run Python within the virtual environment, run

```sh
uv run python
```

As another example, to run a notebook server, run

```sh
uv run jupyter lab
```

<!--- Other documentation and instructions can then be added here as you go,
perhaps replacing the other instructions above as they may become redundant.
-->

## Development

<!--- In bigger projects, we would recommend having separate docs where this
development information can go. However, for such a simple repository, having
it all in the README is fine. -->

Install and run instructions are the same as the above (this is a simple
repository, without tests etc. so there are no development-only dependencies).

### Contributing

This is a very thin repository. There aren't any strict guidelines for
contributing, partly because we don't know what we're trying to achieve (we're
just exploring). If you would like to contribute, it is best to raise an issue
to discuss what you want to do (without a discussion, we can't guarantee that
any contribution can actually be used).
<!--- You may want to update this section as the project evolves. -->

### Repository structure

The repository is very basic. It imposes no structure on you so you can layout
your Python files, notebooks etc. in any way you wish. We do have a basic
`Makefile` which captures key commands in one place (for more thoughts on why
this makes sense, see
[general principles: automation](https://gitlab.com/znicholls/mullet-rse/-/blob/main/book/general-principles/automation.md)).
For an introduction to `make`, see
[this introduction from Software Carpentry](https://swcarpentry.github.io/make-novice/).
Having said this, if you're not interested in `make`, you can just copy the
commands out of the `Makefile` by hand and you will be 90% as happy for a
simple repository like this.

### Tools

In this repository, we use the following tools:

- git for version-control (for more on version control, see
  [general principles: version control](https://gitlab.com/znicholls/mullet-rse/-/blob/main/book/theory/version-control.md))
    - for these purposes, git is a great version-control system so we don't
      complicate things any further. For an introduction to Git, see
      [this introduction from Software Carpentry](http://swcarpentry.github.io/git-novice/).
- [uv](https://docs.astral.sh/uv/) for environment management
  (for more on environment management, see
  [general principles: environment management](https://gitlab.com/znicholls/mullet-rse/-/blob/main/book/theory/environment-management.md))
    - there are lots of environment management systems.
      uv works well in our experience.
    - we track the `uv.lock` file so that the environment
      is completely reproducible on other machines or by other people
      (e.g. if you want a colleague to take a look at what you've done)
- [pre-commit](https://pre-commit.com/) with some very basic settings to get some
  easy wins in terms of maintenance, specifically:
    - code formatting with [ruff](https://docs.astral.sh/ruff/formatter/)
    - basic file checks (removing unneeded whitespace, not committing large
      files etc.)
    - (for more thoughts on the usefulness of pre-commit, see
      [general principles: automation](https://gitlab.com/znicholls/mullet-rse/-/blob/main/book/general-principles/automation.md)
    - track your notebooks using
    [jupytext](https://jupytext.readthedocs.io/en/latest/index.html)
    (for more thoughts on the usefulness of Jupytext, see
    [tips and tricks: Jupytext](https://gitlab.com/znicholls/mullet-rse/-/blob/main/book/tips-and-tricks/managing-notebooks-jupytext.md))
        - this avoids nasty merge conflicts and incomprehensible diffs

## Original template

This project was generated from this template:
[basic python repository](https://gitlab.com/openscm/copier-basic-python-repository).
[copier](https://copier.readthedocs.io/en/stable/) is used to manage and
distribute this template.
