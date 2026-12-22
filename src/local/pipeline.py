"""
The daily search: search, resolve, and record what each use case concluded

```text
search    every leaf of every requirement, CMIP5/6/7, saved with its files
resolve   loop: solve -> find parents / find aux / enrich -> solve again,
          until nothing is left to look up (or MAX_ROUNDS)
record    every group's verdict, in our own tables (local.snapshots)
```

Nothing here downloads. What a run records is what the email reports, and what the
download worker (step 4) will queue.
"""

from __future__ import annotations

import datetime
import json
import logging
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path

import httpx
from esmporium.db import (
    DatabaseCatalogue,
    build_header_read_health_selector,
    enrich_by_id,
    find_aux_by_id,
)
from esmporium.query import Query
from esmporium.requirements import SolveResult, requirement, solve
from sqlalchemy import Engine
from sqlmodel import Session

from local.esgf import (
    AUX_LINKER,
    HEADER_BUDGET,
    header_readers,
    http_client,
    search_health,
    search_requirement,
    search_selector,
    walk_parents,
)
from local.progress import SearchProgress
from local.snapshots import DailyRun, create_tables, record_run, start_run
from local.use_cases import PROJECTS, UseCase

logger = logging.getLogger(__name__)

MAX_ROUNDS = 12
"""How many solve -> look up rounds to allow before recording what we have"""

ENRICH_CHUNK = 64
"""
Versions handed to `enrich_by_id` at once

So the watch view can count them off, and each call's transaction (which holds the
write lock through its header reads, esmporium-fixes item 14) stays short.
"""

TRIES_PER_RUN = 2
"""
How many times one run may look up the same thing (a parent walk, an aux link, an
enrichment)

Twice rather than once because the steps feed each other: enrichment can record
parent facts from a file's global attributes which outrank what a walk resolved, so
the version needs walking again; and the re-walk links a parent whose branch point
then needs enriching again (found 2026-12-21 on CMIP7 ACCESS-ESM1-6 TCR). Anything
which genuinely cannot be resolved costs at most double, and is tried again
tomorrow.
"""


def narrowed(
    use_case: UseCase,
    *,
    models: Sequence[str] = (),
    projects: Sequence[str] = (),
) -> UseCase:
    """
    Get a use case limited to some models and/or projects, for a quick run

    Parameters
    ----------
    use_case
        The use case

    models
        Only these models, or every model if empty

    projects
        Only these projects, or every project if empty

    Returns
    -------
    :
        The same use case, its requirement narrowed and renamed
    """
    if not models and not projects:
        return use_case

    original = use_case.requirement
    where: dict[str, object] = {
        "project": tuple(projects) or PROJECTS,
        "reporting_interval": "mon",
    }
    if models:
        where["model"] = tuple(models)

    return UseCase(
        key=use_case.key,
        requirement=requirement(
            name=f"{original.name}-{scope_label(models=models, projects=projects)}",
            tree=original.tree,
            where=Query(**where),
            group_by=original.group_by,
            rank=original.rank,
        ),
        column=use_case.column,
        experiments=use_case.experiments,
    )


def scope_label(*, models: Sequence[str] = (), projects: Sequence[str] = ()) -> str:
    """Name what a run was narrowed to, e.g. `full` or `models=MIROC6`"""
    parts = []
    if projects:
        parts.append(f"projects={'+'.join(sorted(projects))}")
    if models:
        parts.append(f"models={'+'.join(sorted(models))}")
    return ";".join(parts) or "full"


def summarise(name: str, result: SolveResult) -> str:
    """Summarise one solve in a line"""
    waiting = Counter(group.status.value for group in result.couldnt_answer.values())
    return (
        f"{name}: satisfied={len(result.satisfied)} "
        f"unsatisfied={len(result.unsatisfied)} ambiguous={len(result.ambiguous)} "
        f"couldnt_answer={len(result.couldnt_answer)} {dict(waiting) or ''}"
    )


def verdict(result: SolveResult) -> str:
    """Summarise one solve for the watch view, e.g. `12 satisfied, 30 waiting`"""
    return (
        f"{len(result.satisfied)} satisfied, {len(result.unsatisfied)} unsatisfied, "
        f"{len(result.ambiguous)} ambiguous, {len(result.couldnt_answer)} waiting"
    )


def solve_all(
    engine: Engine, use_cases: Mapping[str, UseCase]
) -> dict[str, SolveResult]:
    """Solve every use case against the database"""
    catalogue = DatabaseCatalogue(engine)
    return {key: solve(uc.requirement, catalogue) for key, uc in use_cases.items()}


def enrich_in_chunks(  # noqa: PLR0913
    engine: Engine,
    inputs: Sequence,
    *,
    client: httpx.Client,
    selector,
    executors,
    failures: dict[int, str] | None,
    progress: SearchProgress,
) -> None:
    """
    Read time information for `inputs`, `ENRICH_CHUNK` at a time, counting them off

    Why each version's could not be read goes into `failures`, if given.
    """
    progress.start_step("file headers", len(inputs))
    rows: Counter = Counter()
    n_cannot = 0
    for start in range(0, len(inputs), ENRICH_CHUNK):
        chunk = inputs[start : start + ENRICH_CHUNK]
        with Session(engine) as session:
            report = enrich_by_id(
                session,
                chunk,
                client=client,
                selector=selector,
                header_budget=HEADER_BUDGET,
                executors=executors,
            )
            session.commit()
        rows.update(report.rows_written)
        n_cannot += len(report.cannot_enrich)
        if failures is not None:
            for failed in report.cannot_enrich:
                failures[failed.dataset_version_id] = failed.reason
        progress.advance(len(chunk))
    logger.info("  rows=%s cannot_enrich=%d", dict(rows), n_cannot)


def resolve(  # noqa: PLR0913
    engine: Engine,
    use_cases: Mapping[str, UseCase],
    *,
    max_rounds: int = MAX_ROUNDS,
    reports_dir: Path | None = None,
    enrich_failures: dict[int, str] | None = None,
    progress: SearchProgress | None = None,
) -> dict[str, SolveResult]:
    """
    Solve, look up whatever the solves say is missing, and solve again

    Each input is tried at most `TRIES_PER_RUN` times per run: one which cannot be
    resolved (no node serves its header, no aux published) would otherwise be asked
    for every round. Tomorrow's run tries it again.

    Parameters
    ----------
    engine
        The database, holding the searches' results

    use_cases
        What to solve, by key

    max_rounds
        Most rounds before giving up and keeping what we have

    reports_dir
        If given, each use case's full explanation is written here, per round

    enrich_failures
        If given, filled with why each dataset version's time information could not
        be read (esmporium's reason, the last one seen), by version id; the email
        tells a node being down from a file which cannot be read with it

    progress
        Where to say how far the rounds have got, for `scm-data watch-search`

    Returns
    -------
    :
        The final solve of each use case
    """
    progress = progress or SearchProgress(None)
    observer = search_health(engine)
    tried_parents: Counter = Counter()
    tried_aux: Counter = Counter()
    tried_enrich: Counter = Counter()

    def fresh(inputs, tried: Counter) -> list:
        new = [each for each in dict.fromkeys(inputs) if tried[each] < TRIES_PER_RUN]
        tried.update(new)
        return new

    with http_client() as client, header_readers() as header_executors:
        results = solve_all(engine, use_cases)
        for round_ in range(1, max_rounds + 1):
            for key, result in results.items():
                logger.info("round %d: %s", round_, summarise(key, result))
            progress.update(
                round=round_,
                step=None,
                verdicts={key: verdict(r) for key, r in results.items()},
            )
            if reports_dir is not None:
                write_explanations(reports_dir, results, f"round{round_:02d}")

            parents = fresh(
                sorted(
                    i for r in results.values() for i in r.find_parents_by_id_inputs
                ),
                tried_parents,
            )
            aux = fresh(
                (i for r in results.values() for i in r.find_aux_by_id_inputs),
                tried_aux,
            )
            enrich = fresh(
                (i for r in results.values() for i in r.enrich_by_id_inputs),
                tried_enrich,
            )
            if not (parents or aux or enrich):
                logger.info("resolve: settled after %d round(s)", round_)
                progress.milestone(f"settled after {round_} round(s)")
                break

            # Read fresh every round: what the last round learnt orders this one.
            selector = search_selector(engine)
            header_selector = build_header_read_health_selector(engine)

            if parents:
                logger.info("round %d: parents of %d version(s)", round_, len(parents))
                progress.milestone(
                    f"round {round_}: parents of {len(parents)} version(s)"
                )
                progress.start_step("parents", len(parents))
                walk_parents(
                    engine,
                    parents,
                    client=client,
                    observer=observer,
                    selector=selector,
                    header_selector=header_selector,
                    header_executors=header_executors,
                    on_walked=progress.advance,
                )

            if aux:
                logger.info("round %d: aux for %d input(s)", round_, len(aux))
                progress.start_step("cell areas", len(aux))
                with Session(engine) as session:
                    linked = find_aux_by_id(
                        session,
                        aux,
                        linker=AUX_LINKER,
                        selector=selector,
                        client=client,
                        api_call_observer=observer,
                    )
                    session.commit()
                logger.info(
                    "  found=%d none_found=%d ambiguous=%d",
                    len(linked.found),
                    len(linked.none_found),
                    len(linked.ambiguous),
                )
                progress.advance(len(aux))

            if enrich:
                logger.info("round %d: enriching %d input(s)", round_, len(enrich))
                progress.milestone(
                    f"round {round_}: file headers for {len(enrich)} input(s)"
                )
                enrich_in_chunks(
                    engine,
                    enrich,
                    client=client,
                    selector=header_selector,
                    executors=header_executors,
                    failures=enrich_failures,
                    progress=progress,
                )

            results = solve_all(engine, use_cases)
        else:
            logger.warning("resolve: still unsettled after %d rounds", max_rounds)

    if reports_dir is not None:
        write_explanations(reports_dir, results, "final")
    for key, result in results.items():
        logger.info("final: %s", summarise(key, result))

    return results


def write_explanations(
    reports_dir: Path, results: Mapping[str, SolveResult], label: str
) -> None:
    """Write each use case's full explanation, for digging into one group"""
    reports_dir.mkdir(parents=True, exist_ok=True)
    for key, result in results.items():
        (reports_dir / f"{key}-{label}.txt").write_text(result.explain())


def run_daily(  # noqa: PLR0913
    engine: Engine,
    use_cases: Mapping[str, UseCase],
    *,
    scope: str,
    search: bool = True,
    search_only: Collection[str] | None = None,
    every_index: bool = True,
    max_workers: int = 4,
    reports_dir: Path | None = None,
    progress: SearchProgress | None = None,
) -> DailyRun:
    """
    Search, resolve and record one run

    Parameters
    ----------
    engine
        The database

    use_cases
        What to run, by key (already narrowed, if this is a narrowed run)

    scope
        What the run was narrowed to; see [scope_label][(m).scope_label]

    search
        Whether to search ESGF first. `False` re-solves what the database already
        holds, which is quick and useful when only the requirements changed.

    search_only
        Search ESGF for these use cases only, but solve and record every one of
        `use_cases` from what the database holds. For building up a day's runs a few
        use cases at a time, where the earlier ones were searched an hour ago. The
        daily search leaves this as `None`: every use case is searched afresh.

    every_index
        Ask every search index, not only the first to answer

    max_workers
        Searches run at once

    reports_dir
        Where to write the solves' full explanations, if anywhere

    progress
        Where to say how far the run has got, for `scm-data watch-search`

    Returns
    -------
    :
        The finished run
    """
    progress = progress or SearchProgress(None)
    create_tables(engine)
    run = start_run(engine, scope, list(use_cases))
    started = datetime.datetime.now(datetime.UTC)
    unanswered: list[str] = []
    to_search = [
        key
        for key in use_cases
        if search and (search_only is None or key in search_only)
    ]
    progress.update(use_cases=list(use_cases), to_search=len(to_search))
    progress.milestone(f"run {run.id} started: {', '.join(use_cases)}")

    if search:
        observer = search_health(engine)
        with http_client() as client:
            for key, use_case in use_cases.items():
                if search_only is not None and key not in search_only:
                    logger.info("search: %s skipped, solved from the database", key)
                    continue
                logger.info("search: %s", key)
                progress.update(searching=key)
                report = search_requirement(
                    engine,
                    use_case.requirement,
                    client=client,
                    observer=observer,
                    every_index=every_index,
                    max_workers=max_workers,
                )
                logger.info(
                    "search: %s done, %d search(es), %d record(s), %d unanswered",
                    key,
                    report.n_searches,
                    report.n_records,
                    len(report.unanswered),
                )
                unanswered += [f"{key} {each}" for each in report.unanswered]
                progress.update(searched=progress.state.searched + 1, searching="")
                progress.milestone(
                    f"searched {key}: {report.n_records} record(s), "
                    f"{len(report.unanswered)} unanswered"
                )

    enrich_failures: dict[int, str] = {}
    results = resolve(
        engine,
        use_cases,
        reports_dir=reports_dir,
        enrich_failures=enrich_failures,
        progress=progress,
    )

    run.complete = search and not unanswered
    run.unanswered = json.dumps(unanswered)
    run = record_run(engine, run, results, use_cases, enrich_failures)
    progress.update(verdicts={key: verdict(r) for key, r in results.items()})
    progress.milestone(f"run {run.id} recorded")
    logger.info(
        "run %d recorded (%s, complete=%s) in %s",
        run.id,
        scope,
        run.complete,
        datetime.datetime.now(datetime.UTC) - started,
    )
    return run
