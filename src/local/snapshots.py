"""
What each daily run concluded, and what changed since the run before

WORKAROUND(esmporium-8): esmporium tracks how *datasets* change between searches,
but not how *solves* change, and "which model-variants newly satisfy a requirement"
is a question about solves. So every run's verdict on every group is stored here,
in our own tables beside esmporium's (same database file, separate registry, so
esmporium's migrations never touch them), and two runs are compared.

A group is one model-variant (and, for requirements repeated per experiment, one
experiment) of one use case: exactly what a cell of the email's tables counts.
"""

from __future__ import annotations

import datetime
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from importlib.metadata import PackageNotFoundError, distribution

from esmporium.db import linked_parent_version
from esmporium.db.schema import Dataset, DatasetVersion
from esmporium.requirements import (
    Explanation,
    MissingTimeFact,
    SolveResult,
    UnsolvedGroup,
)
from sqlalchemy import Engine
from sqlalchemy.orm import registry
from sqlmodel import Field, Session, SQLModel, col, select

from local.use_cases import UseCase


class LocalBase(SQLModel, registry=registry()):
    """Base of this repository's own tables, kept apart from esmporium's registry"""


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


class GroupStatus(StrEnum):
    """What a run concluded about one group"""

    SATISFIED = "satisfied"
    UNSATISFIED = "unsatisfied"
    AMBIGUOUS = "ambiguous"
    COULDNT_ANSWER = "couldnt_answer"
    """Not checked: e.g. no node would serve the header with its branch time"""


class DailyRun(LocalBase, table=True):
    """One run of the daily search: what was searched, and whether it all answered"""

    id: int | None = Field(default=None, primary_key=True)
    started_at: datetime.datetime = Field(default_factory=_utcnow)
    finished_at: datetime.datetime | None = None

    scope: str = Field(index=True)
    """
    What the run was narrowed to, e.g. `full` or `models=MIROC6`

    Runs are only ever compared with an earlier run of the same scope: a run of one
    model compared with a full run would report every other model as lost. A
    `;use_cases=...` suffix (a run of some use cases only) is not part of that: runs
    of different use cases are compared on the use cases they share.
    """

    use_cases: str
    """The use-case keys solved, comma separated"""

    @property
    def use_case_keys(self) -> frozenset[str]:
        """The use-case keys solved"""
        return frozenset(key for key in self.use_cases.split(",") if key)

    @property
    def base_scope(self) -> str:
        """The scope without its `;use_cases=...` part: what runs are compared by"""
        return self.scope.split(";use_cases=")[0]

    complete: bool = False
    """Whether every search was answered. An incomplete run's losses are suspect."""

    unanswered: str = "[]"
    """JSON list of the searches no index answered"""

    esmporium_commit: str | None = None
    """The esmporium commit the run used, for reading old results correctly"""


class GroupResult(LocalBase, table=True):
    """One run's verdict on one group of one use case"""

    id: int | None = Field(default=None, primary_key=True)
    run_id: int = Field(foreign_key="dailyrun.id", index=True)
    use_case: str = Field(index=True)
    requirement_hash: str
    column: str
    """The email column the group counts in"""

    project: str
    model: str
    variant_label: str
    experiment: str | None = None
    """Set only for requirements which group by experiment"""

    status: GroupStatus = Field(index=True)
    reason: str = ""
    """Why, when not satisfied: the deepest failing part of the explanation"""

    version_ids: str = "[]"
    """JSON list of the chosen dataset versions, parents and aux included"""

    notes: str = "[]"
    """JSON list of the solve's notes, e.g. that the control lacks its ideal padding"""


def create_tables(engine: Engine) -> None:
    """Create this repository's tables if they are not there"""
    # Every module defining a table has to be imported first, or its table is not in
    # the metadata yet and is silently not created.
    import local.downloading  # noqa: F401, PLC0415

    LocalBase.metadata.create_all(engine)


def esmporium_commit() -> str | None:
    """Get the git commit esmporium was installed from, if it was"""
    try:
        text = distribution("esmporium").read_text("direct_url.json")
    except PackageNotFoundError:  # pragma: no cover
        return None
    if not text:
        return None
    return json.loads(text).get("vcs_info", {}).get("commit_id")


def _failure_reasons(explanation: Explanation, limit: int = 2) -> list[str]:
    """Get the deepest parts of an explanation which are not OK"""
    found: list[str] = []

    def is_ok(node: Explanation) -> bool:
        return node.status.value in {"satisfied", "degraded", "absent"}

    def walk(node: Explanation) -> None:
        if is_ok(node):
            return
        failing = [part for part in node.parts if not is_ok(part)]
        if not failing:
            text = node.subject + (f": {node.message}" if node.message else "")
            found.append(" ".join(text.split()))
            return
        for part in failing:
            walk(part)

    walk(explanation)
    return found[:limit]


class EnrichmentCause(StrEnum):
    """
    Why a group's time information could not be read, where we can tell

    esmporium gives one status, `needs_enrichment`, for all of these, and they want
    different things done: a node coming back, a bigger budget, an esmporium fix.
    """

    NODE_NOT_SERVING = "node_not_serving"
    """No data node (and no local copy) served the file's header"""

    HEADER_TOO_LARGE = "header_too_large"
    """The header needed more requests than `HEADER_BUDGET` allows"""

    CMIP5_BRANCH_UNITS = "cmip5_branch_units"
    """CMIP5 publishes its branch time without units, so no branch point is placed"""


NODE_NOT_SERVING_TEXT = "no downloaded copy or data node served a header"
OVER_BUDGET_TEXT = "allowed per file"
"""
How esmporium words the two reads which fail (`enrich_by_id`'s `cannot_enrich`)

Matched on text: esmporium gives the reason as a string only. If esmporium rewords
them, the email falls back to "time information not yet recorded"; the unit tests
pin these strings.
"""


def enrichment_cause(
    group: UnsolvedGroup,
    project: str,
    failures: Mapping[int, str],
    parent_of: Callable[[int], int | None],
) -> EnrichmentCause | None:
    """
    Say why a group waiting on time information is still waiting, if we can tell

    Parameters
    ----------
    group
        The group, as the solve left it

    project
        Its project

    failures
        Why each version's time information could not be read this run, by id

    parent_of
        The parent version a version is linked to. A branch point needs the
        parent's header too, and that is often the read which failed.

    Returns
    -------
    :
        The cause, or `None` if it is not one we recognise
    """
    if group.status.value != "needs_enrichment":
        return None

    wants_branch = False
    texts: list[str] = []
    for each in group.enrich_by_id_inputs:
        ids = [each.dataset_version_id]
        if MissingTimeFact(each.missing) == MissingTimeFact.BRANCH_POINT:
            wants_branch = True
            if (parent := parent_of(each.dataset_version_id)) is not None:
                ids.append(parent)
        texts += [failures[i] for i in ids if i in failures]

    if any(NODE_NOT_SERVING_TEXT in text for text in texts):
        return EnrichmentCause.NODE_NOT_SERVING
    if any(OVER_BUDGET_TEXT in text for text in texts):
        return EnrichmentCause.HEADER_TOO_LARGE
    if project == "CMIP5" and wants_branch:
        return EnrichmentCause.CMIP5_BRANCH_UNITS
    return None


def _rows_for(
    run_id: int,
    use_case: UseCase,
    result: SolveResult,
    cause_of: Callable[[UnsolvedGroup, str], EnrichmentCause | None] = (
        lambda _group, _project: None
    ),
) -> Iterable[GroupResult]:
    """Turn one solve into one row per group"""
    req_hash = result.requirement.requirement_hash()

    def row(key, status: GroupStatus, **extra) -> GroupResult:
        group = dict(key)
        return GroupResult(
            run_id=run_id,
            use_case=use_case.key,
            requirement_hash=req_hash,
            column=use_case.column_for(group),
            project=str(group.get("project")),
            model=str(group.get("model")),
            variant_label=str(group.get("variant_label")),
            experiment=group.get("experiment"),
            status=status,
            **extra,
        )

    for key, solution in result.satisfied.items():
        ids: dict[int, None] = {}
        for entries in solution.roles.values():
            ids.update(dict.fromkeys(entry.id for entry in entries))
        for lineage in solution.lineages:
            ids.update(dict.fromkeys(entry.id for entry in lineage.members))
        yield row(
            key,
            GroupStatus.SATISFIED,
            version_ids=json.dumps(sorted(ids)),
            notes=json.dumps(list(solution.notes)),
        )

    for status, groups in (
        (GroupStatus.UNSATISFIED, result.unsatisfied),
        (GroupStatus.AMBIGUOUS, result.ambiguous),
        (GroupStatus.COULDNT_ANSWER, result.couldnt_answer),
    ):
        for key, group in groups.items():
            reasons = _failure_reasons(group.explanation)
            if status is GroupStatus.COULDNT_ANSWER:
                cause = cause_of(group, str(dict(key).get("project")))
                reasons.insert(0, cause.value if cause else group.status.value)
            yield row(key, status, reason="; ".join(reasons))


def record_run(
    engine: Engine,
    run: DailyRun,
    results: Mapping[str, SolveResult],
    use_cases: Mapping[str, UseCase],
    enrich_failures: Mapping[int, str] | None = None,
) -> DailyRun:
    """
    Store a finished run and its verdict on every group

    Parameters
    ----------
    engine
        The database

    run
        The run, already added (so it has an id)

    results
        The final solve of each use case, by key

    use_cases
        The use cases, by key

    enrich_failures
        Why each version's time information could not be read, by id (see
        [enrichment_cause][(m).enrichment_cause])

    Returns
    -------
    :
        The run, marked finished
    """
    failures = enrich_failures or {}
    with Session(engine) as session:

        def cause_of(group: UnsolvedGroup, project: str) -> EnrichmentCause | None:
            return enrichment_cause(
                group,
                project,
                failures,
                lambda version_id: linked_parent_version(session, version_id),
            )

        run = session.merge(run)
        for key, result in results.items():
            session.add_all(_rows_for(run.id, use_cases[key], result, cause_of))  # type: ignore[arg-type]
        run.finished_at = _utcnow()
        session.add(run)
        session.commit()
        session.refresh(run)
    return run


def start_run(engine: Engine, scope: str, use_case_keys: Sequence[str]) -> DailyRun:
    """Record that a run has started, and return it with its id"""
    with Session(engine) as session:
        run = DailyRun(
            scope=scope,
            use_cases=",".join(use_case_keys),
            esmporium_commit=esmporium_commit(),
        )
        session.add(run)
        session.commit()
        session.refresh(run)
    return run


# ------------------------------------------------------------------ comparing runs


class ChangeKind(StrEnum):
    """How a group changed between two runs"""

    NEW = "new"
    """Satisfied now, and not before"""

    LOST = "lost"
    """Satisfied before, and not now"""

    UPDATED = "updated"
    """Satisfied both times, by different dataset versions (e.g. a new version)"""


GroupId = tuple[str, str, str, str, str, str | None]
"""(use case, column, project, model, variant, experiment)"""


def group_id(row: GroupResult) -> GroupId:
    """Get what identifies a group across runs"""
    return (
        row.use_case,
        row.column,
        row.project,
        row.model,
        row.variant_label,
        row.experiment,
    )


@dataclass(frozen=True)
class Change:
    """One group which changed between two runs"""

    kind: ChangeKind
    now: GroupResult | None
    """Today's row, or `None` if the group was not found at all today"""

    before: GroupResult
    """The previous run's row; for NEW, a stand-in for today's"""

    why: str = ""
    """For LOST, why it is no longer satisfied"""


def get_run(engine: Engine, run_id: int | None = None) -> DailyRun | None:
    """Get a run by id, or the latest finished run"""
    with Session(engine) as session:
        if run_id is not None:
            return session.get(DailyRun, run_id)
        return session.exec(
            select(DailyRun)
            .where(col(DailyRun.finished_at).is_not(None))
            .order_by(col(DailyRun.id).desc())
        ).first()


def previous_run(engine: Engine, run: DailyRun) -> DailyRun | None:
    """
    Get the run to compare `run` with

    The latest finished run before it of the same base scope (models and projects)
    sharing at least one use case, preferring one whose searches all answered.
    """
    with Session(engine) as session:
        earlier = [
            each
            for each in session.exec(
                select(DailyRun)
                .where(col(DailyRun.id) < run.id)
                .where(col(DailyRun.finished_at).is_not(None))
                .order_by(col(DailyRun.id).desc())
            ).all()
            if each.base_scope == run.base_scope
            and each.use_case_keys & run.use_case_keys
        ]
    complete = [each for each in earlier if each.complete]
    return (complete or list(earlier) or [None])[0]


def get_results(engine: Engine, run_id: int) -> list[GroupResult]:
    """Get every group a run recorded"""
    with Session(engine) as session:
        return list(
            session.exec(select(GroupResult).where(GroupResult.run_id == run_id)).all()
        )


def _retracted_among(engine: Engine, version_ids: Iterable[int]) -> list[str]:
    """Name the versions among `version_ids` which are now retracted"""
    ids = list(version_ids)
    if not ids:
        return []
    with Session(engine) as session:
        rows = session.exec(
            select(Dataset.id_project_specific, DatasetVersion.version)
            .join(Dataset, col(Dataset.id) == col(DatasetVersion.dataset_id))
            .where(col(DatasetVersion.id).in_(ids))
            .where(col(DatasetVersion.retracted).is_(True))
        ).all()
    return [f"{id_ps} v{version}" for id_ps, version in rows]


def compare_runs(
    engine: Engine, now: Sequence[GroupResult], before: Sequence[GroupResult]
) -> list[Change]:
    """
    Get every group whose satisfaction changed between two runs

    Parameters
    ----------
    engine
        The database, to look up retractions

    now
        Today's rows

    before
        The previous run's rows

    Returns
    -------
    :
        New, lost and updated groups, in a stable order
    """
    now_by = {group_id(row): row for row in now}
    before_by = {group_id(row): row for row in before}
    changes: list[Change] = []

    for gid, row in now_by.items():
        old = before_by.get(gid)
        if row.status != GroupStatus.SATISFIED:
            continue
        if old is None or old.status != GroupStatus.SATISFIED:
            changes.append(Change(ChangeKind.NEW, row, old or row))
        elif json.loads(old.version_ids) != json.loads(row.version_ids):
            changes.append(Change(ChangeKind.UPDATED, row, old))

    for gid, old in before_by.items():
        if old.status != GroupStatus.SATISFIED:
            continue
        row = now_by.get(gid)
        if row is not None and row.status == GroupStatus.SATISFIED:
            continue
        retracted = _retracted_among(engine, json.loads(old.version_ids))
        if retracted:
            why = "retracted: " + ", ".join(retracted)
        elif row is None:
            why = "no longer found by the search"
        elif row.status == GroupStatus.COULDNT_ANSWER:
            why = f"could not be checked today ({row.reason})"
        else:
            why = f"{GroupStatus(row.status).value}: {row.reason}"
        changes.append(Change(ChangeKind.LOST, row, old, why))

    order = {ChangeKind.NEW: 0, ChangeKind.LOST: 1, ChangeKind.UPDATED: 2}
    changes.sort(
        key=lambda c: (
            order[c.kind],
            group_id(c.now or c.before)[:5],
            str(group_id(c.now or c.before)[5]),
        )
    )
    return changes
