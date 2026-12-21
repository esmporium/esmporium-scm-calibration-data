"""
What we search for, and how it is laid out in the daily email

Every analysis is one esmporium [Requirement][esmporium.requirements.Requirement],
searched across CMIP5, CMIP6 and CMIP7 at once. Requirements are collected into
[TableGroup][local.use_cases.TableGroup]s, one per table in the email: each row of a
table is a model, and each column is either a use case (ECS, TCR, ...) or an
experiment (one ERF forcing, one scenario, ...).

This module is pure configuration: no network, no database. Changing a requirement
here changes its hash, and esmporium then treats it as a new question (see
`OnNameClash` in `esmporium.db`), which is what we want while these are settling.

Adapted from esmporium's `tests/unit/requirements/use_cases.py`. Decisions made in
this repository rather than there (2026-12-21):

- grouped by `project` as well as model and variant, so a model name reused across
  CMIP eras is counted once per era;
- ECS and TCR: the control holds the N years from the branch point (150 and 80),
  ideally with 20 years either side;
- TCRE: the control covers the run's own years, aligned through the branch point,
  ideally with 20 years either side;
- cell areas and ocean fractions are optional (downloaded when they exist); the
  land fraction `sftlf` is **required** for land carbon variables, which are
  published per square metre of land and cannot be totalled without it.

Confirmed with the supervisor (2026-12-21): the ERF experiments are a hard-coded
list; energy balance needs all of rsdt, rlut, rsut and hfds, each traced back to its
control; carbon closure is one column per experiment.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from esmporium.datasets import TimeDelta, TimeStep
from esmporium.query import Query
from esmporium.requirements import (
    Ancestors,
    Aux,
    Covers,
    Leaf,
    Node,
    Requirement,
    SameTimeRange,
    Scope,
    Sibling,
    Spans,
    SpansFromBranchPoint,
    all_of,
    any_of,
    leaf,
    optional,
    requirement,
    scope,
)

from local.ranking import TimeMeanFirst

# ---------------------------------------------------------------------- vocabulary

PROJECTS = ("CMIP7", "CMIP6", "CMIP5")
"""The CMIP eras we search, in the order the email shows them"""

MONTHLY = Query(project=PROJECTS, reporting_interval="mon")
"""Everything here is monthly data, from every era"""

GROUP_BY = ("project", "model", "variant_label")
"""One group per model-variant, per era"""

GROUP_BY_EXPERIMENT = (*GROUP_BY, "experiment")
"""One group per model-variant per experiment, for analyses repeated per experiment"""

CONTROL = ("piControl", "esm-piControl", "esmControl")
"""
The unforced controls, as an alias

`esm-piControl` is the emissions-driven control (CMIP6, CMIP7) and `esmControl` its
CMIP5 spelling.
"""

TO_CONTROL = Ancestors(until=Query(experiment=CONTROL), role="control")
"""Trace each dataset back, through its parents, to the control it branched from"""

YEARS = TimeStep.YEARS
NO_PAD = (TimeDelta(0, YEARS), TimeDelta(0, YEARS))
TWENTY_YEARS_EITHER_SIDE = (TimeDelta(20, YEARS), TimeDelta(20, YEARS))

CONTROL_COVERS_RUN = Covers(
    role="control",
    target="self",
    mode="containment",
    pad=NO_PAD,
    ideal_pad=TWENTY_YEARS_EITHER_SIDE,
)
"""
The control covers every year of the run, aligned through the branch point

Ideally with 20 years either side; without them the group is satisfied but
`Degraded`, with a note saying so.
"""

CONTROL_IDEALLY_COVERS_RUN = Covers(
    role="control",
    target="self",
    mode="containment",
    pad=None,
    ideal_pad=NO_PAD,
)
"""
The control should cover the run, but an analysis can work around it if not

For scenarios, which reach their control through `historical`: a control too short
to cover both is a note on a satisfied group rather than a failure.
"""


def years_from_branch(years: int) -> list[Covers | SpansFromBranchPoint]:
    """
    Get the checks that a run, and its control, hold `years` from the branch point

    Parameters
    ----------
    years
        How many years from the branch point are used

    Returns
    -------
    :
        The run starts at its branch point and is at least `years` long from there,
        and the control overlaps those years, ideally with 20 years either side
    """
    length = TimeDelta(years, YEARS)
    return [
        SpansFromBranchPoint(role="self", at_least=length),
        Covers(
            role="control",
            target="self",
            mode="overlap",
            min_overlap=length,
            pad=NO_PAD,
            ideal_pad=TWENTY_YEARS_EITHER_SIDE,
        ),
    ]


def one_variable(variable: str) -> Leaf:
    """Get a leaf for one variable, in the role named after it"""
    return leaf(Query(variable=variable), variable)


def atmos(variable: str) -> Leaf:
    """Get an atmosphere variable, with its cell areas if published"""
    return one_variable(variable).with_aux(Aux(variable="areacella", required=False))


def land(variable: str) -> Leaf:
    """
    Get a land variable: its land fraction is required, its cell areas optional

    Land carbon variables are `area: mean where land`, i.e. per square metre of land,
    so a global total needs `sftlf`.
    """
    return one_variable(variable).with_aux(
        Aux(variable="sftlf", required=True),
        Aux(variable="areacella", required=False),
    )


def ocean(variable: str) -> Leaf:
    """
    Get an ocean variable, with its cell areas and sea fraction if published

    Both optional: far fewer models publish `sftof` than `areacello`.
    """
    return one_variable(variable).with_aux(
        Aux(variable="areacello", required=False),
        Aux(variable="sftof", required=False),
    )


# ---------------------------------------------------------------------- experiments

ABRUPT_4X = ("abrupt-4xCO2", "abrupt4xCO2")
"""abrupt-4xCO2, in both spellings (CMIP5 has no hyphen)"""

ZEC_1PCT_BRANCHES = (
    "esm-1pct-brch-750PgC",
    "esm-1pct-brch-1000PgC",
    "esm-1pct-brch-2000PgC",
)
"""
The zero-emissions experiments that branch off 1pctCO2

Each is its own experiment, branching from 1pctCO2 once cumulative emissions reach
750, 1000 or 2000 PgC.
"""

ZEC_BELLS = ("esm-bell-750PgC", "esm-bell-1000PgC", "esm-bell-2000PgC")
"""The bell-shaped emissions experiments, one per cumulative emission"""

SCENARIOS_CMIP5 = ("rcp26", "rcp45", "rcp60", "rcp85", "esmrcp85")
SCENARIOS_CMIP6 = (
    "ssp119",
    "ssp126",
    "ssp245",
    "ssp370",
    "ssp434",
    "ssp460",
    "ssp534-over",
    "ssp585",
    "esm-ssp534-over",
    "esm-ssp585",
)
_SCEN7 = ("vl", "l", "ln", "ml", "m", "hl", "h")
SCENARIOS_CMIP7 = tuple(
    f"{prefix}scen7-{name}{suffix}"
    for prefix in ("", "esm-")
    for name in _SCEN7
    for suffix in ("", "-ext")
)
SCENARIOS = (*SCENARIOS_CMIP7, *SCENARIOS_CMIP6, *SCENARIOS_CMIP5)
"""
Every scenario, from every era, in the order they are shown

ScenarioMIP's own experiments plus their emissions-driven (`esm-`) and extension
(`-ext`) versions. Single-forcing and land-use variants run by other MIPs (e.g.
`ssp245-GHG`, `ssp370-lowNTCF`, `esm-scen7-h-AQ`) are left out. Names that do not
exist in an era simply find nothing there.
"""

# Hard-coded, as agreed: every piClim experiment in the CMIP6 and CMIP7
# vocabularies except the control itself and piClim-p4K (an SST warming experiment,
# not a forcing). The supervisor expected transient runs only for all forcings and
# aerosols; histnat and histghg are kept because CMIP6 has them (piClim-histghg was
# on ESGF on 2026-12-21). An experiment nobody ran finds nothing and costs nothing.
ERF_TRANSIENT = (
    "piClim-histall",
    "piClim-histaer",
    "piClim-histnat",
    "piClim-histghg",
    "piClim-spAer-histall",
    "piClim-spAer-histaer",
)
"""Fixed-SST experiments run over the historical period: ERF as a time series"""

ERF_TIMESLICE = (
    "piClim-4xCO2",
    "piClim-anthro",
    "piClim-aer",
    "piClim-ghg",
    "piClim-lu",
    "piClim-CH4",
    "piClim-N2O",
    "piClim-HC",
    "piClim-ODS",
    "piClim-O3",
    "piClim-NOx",
    "piClim-SO2",
    "piClim-NH3",
    "piClim-VOC",
    "piClim-BC",
    "piClim-OC",
    "piClim-NTCF",
    "piClim-AQ",
    "piClim-2xdust",
    "piClim-2xss",
    "piClim-2xfire",
    "piClim-2xDMS",
    "piClim-2xNOx",
    "piClim-2xVOC",
    "piClim-2xBVOC",
    "piClim-2xPOApDMS",
    "piClim-spAer-aer",
    "piClim-spAer-anthro",
)
"""Fixed-SST experiments of about 30 years with one forcing changed"""

ERF_VARIABLES = ("rsdt", "rlut", "rsut")
"""The top-of-atmosphere radiation terms an ERF is the change in"""

SIBLING_CONTROL = Sibling(query=Query(experiment="piClim-control"), role="control")
"""
The fixed-SST control a piClim experiment is compared with

A sibling, not an ancestor: both are children of piControl.
"""

# All four required, each traced back to its control (supervisor, 2026-12-21).
ENERGY_BALANCE_VARIABLES = ("rsdt", "rlut", "rsut", "hfds")

# One column per experiment (supervisor, 2026-12-21), rather than 1pctCO2 required
# and the rest optional as in esmporium's use case.
CARBON_CLOSURE_EXPERIMENTS = (
    "1pctCO2",
    "1pctCO2-bgc",
    "1pctCO2-rad",
    "1pctCO2Ndep",
    "1pctCO2Ndep-bgc",
    "1pctCO2-cdr",
    "esm-1pctCO2",
    *ZEC_1PCT_BRANCHES,
    *ZEC_BELLS,
    "esm-flat10",
    "esm-flat10-zec",
    "esm-flat10-cdr",
    "piControl",
    "esm-piControl",
    "historical",
    "esm-hist",
    *SCENARIOS,
)
"""The experiments carbon-cycle closure is checked in, where a model ran them"""


# ---------------------------------------------------------------- the requirements


RANK = (TimeMeanFirst(),)
"""How every requirement breaks ties between candidates: CMIP7's time means first"""


def _requirement(**kwargs) -> Requirement:
    """Build a requirement with this repository's tie-breakers"""
    return requirement(rank=RANK, **kwargs)


def _named(name: str) -> str:
    """Prefix a requirement name, so ours are easy to tell apart in the database"""
    return f"scm-{name}"


def _gregory(name: str, experiments: str | tuple[str, ...]) -> Scope:
    """Get what a Gregory regression needs from one abrupt CO2 experiment"""
    variables = ("tas", "rsdt", "rlut", "rsut")
    return scope(
        name,
        all_of(*(atmos(variable) for variable in variables))
        .where(Query(experiment=experiments))
        .with_lineage(TO_CONTROL)
        .with_constraints(*years_from_branch(150)),
        constraints=[SameTimeRange(roles=variables)],
    )


ECS = _requirement(
    name=_named("ecs"),
    tree=all_of(
        _gregory("abrupt4x", ABRUPT_4X),
        optional(_gregory("abrupt2x", "abrupt-2xCO2")),
        optional(_gregory("abrupt0p5x", "abrupt-0p5xCO2")),
    ),
    where=MONTHLY,
    group_by=GROUP_BY,
)
"""
Equilibrium climate sensitivity, by Gregory regression

tas, rsdt, rlut and rsut from abrupt-4xCO2, each with its control holding the first
150 years from the branch point. abrupt-2xCO2 and abrupt-0p5xCO2 are used where they
exist.
"""

TCR = _requirement(
    name=_named("tcr"),
    tree=atmos("tas")
    .where(Query(experiment="1pctCO2"))
    .with_lineage(TO_CONTROL)
    .with_constraints(*years_from_branch(80)),
    where=MONTHLY,
    group_by=GROUP_BY,
)
"""
Transient climate response: tas in 1pctCO2

TCR is the mean of years 61 to 80, so the run and its control hold the first 80 years
from the branch point.
"""

TCRE_FLAT10 = _requirement(
    name=_named("tcre-flat10"),
    tree=atmos("tas")
    .where(Query(experiment="esm-flat10"))
    .with_lineage(TO_CONTROL)
    .with_constraints(CONTROL_COVERS_RUN),
    where=MONTHLY,
    group_by=GROUP_BY,
)
"""TCRE from esm-flat10: tas, with a control covering the run"""

TCRE_1PCT = _requirement(
    name=_named("tcre-1pct"),
    tree=all_of(atmos("tas"), ocean("fgco2"), land("nbp"))
    .where(Query(experiment="1pctCO2"))
    .with_lineage(TO_CONTROL)
    .with_constraints(CONTROL_COVERS_RUN),
    where=MONTHLY,
    group_by=GROUP_BY,
)
"""
TCRE from 1pctCO2: tas, and the carbon fluxes the emissions are inferred from

Each of the three has to have a control covering it.
"""


def _zec(experiments: str | tuple[str, ...]) -> Node:
    """
    Get tas, and the carbon fluxes if both are there, each back to its control

    The two fluxes are optional together: an emissions budget needs both.
    """
    return (
        all_of(atmos("tas"), optional(all_of(ocean("fgco2"), land("nbp"))))
        .where(Query(experiment=experiments))
        .with_lineage(TO_CONTROL)
        .with_constraints(CONTROL_COVERS_RUN)
    )


ZEC_FLAT10 = _requirement(
    name=_named("zec-flat10"),
    tree=_zec("esm-flat10-zec"),
    where=MONTHLY,
    group_by=GROUP_BY,
)
"""Zero emissions commitment from esm-flat10-zec, via esm-flat10 to the control"""

ZEC_1PCT = _requirement(
    name=_named("zec-1pct"),
    tree=_zec(ZEC_1PCT_BRANCHES),
    where=MONTHLY,
    group_by=GROUP_BY_EXPERIMENT,
)
"""Zero emissions commitment from each 1pctCO2 branch, via 1pctCO2 to the control"""

ZEC_BELL = _requirement(
    name=_named("zec-bell"),
    tree=_zec(ZEC_BELLS),
    where=MONTHLY,
    group_by=GROUP_BY_EXPERIMENT,
)
"""Zero emissions commitment from each bell-shaped emissions pathway"""

FLAT10_CDR = _requirement(
    name=_named("flat10-cdr"),
    tree=_zec("esm-flat10-cdr"),
    where=MONTHLY,
    group_by=GROUP_BY,
)
"""The response to carbon dioxide removal, from esm-flat10-cdr"""


def _erf(experiments: tuple[str, ...]) -> Node:
    """Get the radiation terms in each experiment and in its piClim-control"""
    return (
        all_of(*(atmos(variable) for variable in ERF_VARIABLES))
        .where(Query(experiment=experiments))
        .with_lineage(SIBLING_CONTROL)
    )


ERF_TRANSIENT_REQ = _requirement(
    name=_named("erf-transient"),
    tree=_erf(ERF_TRANSIENT).with_constraints(
        Spans(role="control", at_least=TimeDelta(30, YEARS))
    ),
    where=MONTHLY,
    group_by=GROUP_BY_EXPERIMENT,
)
"""
ERF over time: each year of the run against the mean of piClim-control

The two never span the same years, so the only check is that the control is long
enough to average: at least 30 years.
"""

ERF_TIMESLICE_REQ = _requirement(
    name=_named("erf-timeslice"),
    tree=_erf(ERF_TIMESLICE).with_constraints(SameTimeRange(roles=("self", "control"))),
    where=MONTHLY,
    group_by=GROUP_BY_EXPERIMENT,
)
"""ERF of one forcing agent: the run and its control over the same years"""

TAS_SCENARIOS = _requirement(
    name=_named("tas-scenario-anomalies"),
    tree=atmos("tas")
    .where(Query(experiment=SCENARIOS))
    .with_lineage(TO_CONTROL)
    .with_constraints(CONTROL_IDEALLY_COVERS_RUN),
    where=MONTHLY,
    group_by=GROUP_BY_EXPERIMENT,
)
"""tas in each scenario, relative to the control it reaches through historical"""

ENERGY_BALANCE = _requirement(
    name=_named("energy-balance-scenario-anomalies"),
    tree=all_of(
        *(
            atmos(variable)
            for variable in ENERGY_BALANCE_VARIABLES
            if variable != "hfds"
        ),
        ocean("hfds"),
    )
    .where(Query(experiment=SCENARIOS))
    .with_lineage(TO_CONTROL)
    .with_constraints(CONTROL_IDEALLY_COVERS_RUN),
    where=MONTHLY,
    group_by=GROUP_BY_EXPERIMENT,
)
"""The top-of-atmosphere imbalance and ocean heat uptake in each scenario"""

CARBON_CLOSURE = _requirement(
    name=_named("carbon-closure"),
    tree=all_of(
        # The pools as a total, or else their four parts; productivity as net, or
        # else gross minus autotrophic respiration.
        any_of(
            land("cLand"),
            all_of(land("cVeg"), land("cLitter"), land("cSoil"), land("cProduct")),
        ),
        any_of(land("npp"), all_of(land("gpp"), land("ra"))),
        land("rh"),
        optional(land("fAnthDisturb")),
        optional(land("fProductDecomp")),
        optional(land("fFireNat")),
        optional(land("fFire")),
        # A flux into river cells, so its aux is the river grid's cell area.
        optional(
            one_variable("fCLandToOcean").with_aux(
                Aux(variable="areacellr", required=True)
            )
        ),
        # CMIP6 spells it fLuc: both accepted, one role.
        optional(
            leaf(Query(variable=("fLuc", "fLUC")), "fLuc").with_aux(
                Aux(variable="sftlf", required=True)
            )
        ),
    ).where(Query(experiment=CARBON_CLOSURE_EXPERIMENTS)),
    where=MONTHLY,
    group_by=GROUP_BY_EXPERIMENT,
)
"""Land carbon pools and fluxes whose budget has to close, per experiment"""


# ----------------------------------------------------------------- email layout


@dataclass(frozen=True)
class UseCase:
    """
    One requirement, and where its satisfied groups are counted in a table
    """

    key: str
    """Short, stable name, used on the command line and in our own tables"""

    requirement: Requirement
    """What is searched for and solved"""

    column: str | None = None
    """
    The column every satisfied group is counted in

    `None` means the column is the group's experiment, for requirements which fan
    out over experiments (`group_by` includes `experiment`).
    """

    experiments: tuple[str, ...] = ()
    """
    For a requirement which fans out over experiments, every experiment it can give
    a column for. Used to show a column even when nothing satisfies it.
    """

    def __post_init__(self) -> None:
        """Check the column choice matches how the requirement groups"""
        fans_out = "experiment" in self.requirement.group_by
        if fans_out == (self.column is not None):
            msg = (
                f"{self.key}: column must be None exactly when the requirement groups "
                f"by experiment (group_by={self.requirement.group_by})"
            )
            raise ValueError(msg)
        if fans_out != bool(self.experiments):
            msg = f"{self.key}: experiments must be given exactly when it fans out"
            raise ValueError(msg)

    @property
    def columns(self) -> tuple[str, ...]:
        """Every column this use case can be counted in"""
        return (self.column,) if self.column is not None else self.experiments

    def column_for(self, group: dict[str, str | None]) -> str:
        """
        Get the column a satisfied group is counted in

        Parameters
        ----------
        group
            The group's facets, e.g. `{"project": "CMIP6", "model": ..., ...}`

        Returns
        -------
        :
            The column's label
        """
        if self.column is not None:
            return self.column

        experiment = group.get("experiment")
        if experiment is None:  # pragma: no cover - group_by guarantees it
            msg = f"{self.key}: group {group} has no experiment"
            raise ValueError(msg)

        return experiment


@dataclass(frozen=True)
class TableGroup:
    """One table in the email: rows are models, columns are use cases or experiments"""

    key: str
    """Short, stable name"""

    title: str
    """The table's heading"""

    use_cases: tuple[UseCase, ...]
    """What is counted in it"""

    column_order: tuple[str, ...] = field(default=())
    """
    The order columns are shown in, for tables whose columns are experiments

    Columns not listed come after, alphabetically.
    """

    column_labels: dict[str, str] = field(default_factory=dict)
    """Shorter headings for some columns, e.g. an experiment id; others show as is"""

    hide_empty_columns: bool = False
    """
    Leave out columns nothing satisfies, for tables too wide to show whole (the
    scenario tables: one column per scenario, over forty of them)
    """

    def use_case_of(self, column: str) -> UseCase | None:
        """Get the use case a column counts, if any"""
        for use_case in self.use_cases:
            if column in use_case.columns:
                return use_case
        return None

    def label(self, column: str) -> str:
        """Get the heading a column is shown under"""
        return self.column_labels.get(column, column)


TABLE_GROUPS: tuple[TableGroup, ...] = (
    TableGroup(
        key="climate-response",
        title="Climate response: ECS, TCR, TCRE and ZEC",
        use_cases=(
            UseCase("ecs", ECS, column="ECS"),
            UseCase("tcr", TCR, column="TCR"),
            UseCase("tcre-flat10", TCRE_FLAT10, column="TCRE flat10"),
            UseCase("tcre-1pct", TCRE_1PCT, column="TCRE 1pct"),
            UseCase("zec-flat10", ZEC_FLAT10, column="ZEC flat10"),
            UseCase("zec-1pct", ZEC_1PCT, experiments=ZEC_1PCT_BRANCHES),
            UseCase("zec-bell", ZEC_BELL, experiments=ZEC_BELLS),
            UseCase("flat10-cdr", FLAT10_CDR, column="flat10 CDR"),
        ),
        column_order=(
            "ECS",
            "TCR",
            "TCRE flat10",
            "TCRE 1pct",
            "ZEC flat10",
            *ZEC_1PCT_BRANCHES,
            *ZEC_BELLS,
            "flat10 CDR",
        ),
        column_labels={
            **{
                e: f"ZEC 1pct {e.split('-')[-1].removesuffix('PgC')}"
                for e in ZEC_1PCT_BRANCHES
            },
            **{
                e: f"ZEC bell {e.split('-')[-1].removesuffix('PgC')}" for e in ZEC_BELLS
            },
        },
    ),
    TableGroup(
        key="erf",
        title="Effective radiative forcing (transient and timeslice)",
        use_cases=(
            UseCase("erf-transient", ERF_TRANSIENT_REQ, experiments=ERF_TRANSIENT),
            UseCase("erf-timeslice", ERF_TIMESLICE_REQ, experiments=ERF_TIMESLICE),
        ),
        column_order=(*ERF_TRANSIENT, *ERF_TIMESLICE),
    ),
    TableGroup(
        key="tas-scenarios",
        title="tas anomalies in scenarios",
        use_cases=(
            UseCase("tas-scenario-anomalies", TAS_SCENARIOS, experiments=SCENARIOS),
        ),
        column_order=SCENARIOS,
        hide_empty_columns=True,
    ),
    TableGroup(
        key="energy-balance",
        title="Energy balance anomalies in scenarios",
        use_cases=(
            UseCase(
                "energy-balance-scenario-anomalies",
                ENERGY_BALANCE,
                experiments=SCENARIOS,
            ),
        ),
        column_order=SCENARIOS,
        hide_empty_columns=True,
    ),
    TableGroup(
        key="carbon-closure",
        title="Carbon closure",
        use_cases=(
            UseCase(
                "carbon-closure",
                CARBON_CLOSURE,
                experiments=CARBON_CLOSURE_EXPERIMENTS,
            ),
        ),
        column_order=CARBON_CLOSURE_EXPERIMENTS,
    ),
)
"""Every table in the email, in order"""


def all_use_cases(
    groups: Sequence[TableGroup] = TABLE_GROUPS,
) -> dict[str, UseCase]:
    """
    Get every use case, by key

    Parameters
    ----------
    groups
        The tables to collect them from

    Returns
    -------
    :
        Use cases by key, in table order

    Raises
    ------
    ValueError
        Two use cases share a key, or two share a requirement name
    """
    out: dict[str, UseCase] = {}
    names: set[str] = set()
    for group in groups:
        for use_case in group.use_cases:
            if use_case.key in out:
                msg = f"Two use cases are keyed {use_case.key!r}"
                raise ValueError(msg)
            if use_case.requirement.name in names:
                msg = f"Two requirements are named {use_case.requirement.name!r}"
                raise ValueError(msg)
            out[use_case.key] = use_case
            names.add(use_case.requirement.name)

    return out
