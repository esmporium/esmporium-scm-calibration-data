"""
Tests of the use-case configuration, all offline
"""

import pytest
from esmporium.search.search.planning import to_search_plan

from local.use_cases import (
    ECS,
    PROJECTS,
    SCENARIOS,
    TABLE_GROUPS,
    UseCase,
    all_use_cases,
)

USE_CASES = all_use_cases()


def test_keys_and_names_are_unique():
    assert len(USE_CASES) == sum(len(group.use_cases) for group in TABLE_GROUPS)


@pytest.mark.parametrize("key", USE_CASES)
def test_compiles_to_a_search_plan(key):
    plan = to_search_plan(USE_CASES[key].requirement)
    assert plan.leaves
    for leaf_search in plan.leaves:
        assert set(leaf_search.query.project) == set(PROJECTS)
        assert leaf_search.query.reporting_interval == ("mon",)


@pytest.mark.parametrize("key", USE_CASES)
def test_hash_is_stable(key):
    requirement = USE_CASES[key].requirement
    assert requirement.requirement_hash() == requirement.requirement_hash()
    assert requirement.name.startswith("scm-")


@pytest.mark.parametrize("key", USE_CASES)
def test_groups_by_project(key):
    # A model name reused across eras must be counted once per era.
    assert "project" in USE_CASES[key].requirement.group_by


def test_column_must_match_grouping():
    with pytest.raises(ValueError, match="column must be None"):
        UseCase("bad", ECS)  # ECS does not fan out, so needs a fixed column

    with pytest.raises(ValueError, match="column must be None"):
        UseCase("bad", USE_CASES["zec-1pct"].requirement, column="ZEC 1pct")


def test_column_for():
    assert USE_CASES["tcr"].column_for({"model": "M"}) == "TCR"
    assert (
        USE_CASES["zec-1pct"].column_for({"experiment": "esm-1pct-brch-750PgC"})
        == "esm-1pct-brch-750PgC"
    )


def test_scenarios_have_no_duplicates_and_cover_every_era():
    assert len(SCENARIOS) == len(set(SCENARIOS))
    assert "rcp45" in SCENARIOS
    assert "ssp245" in SCENARIOS
    assert "scen7-m" in SCENARIOS
    assert "esm-scen7-h-ext" in SCENARIOS


def test_every_column_belongs_to_a_use_case():
    # So a column can always say whether its use case was checked in a run.
    from local.use_cases import TABLE_GROUPS  # noqa: PLC0415

    for group in TABLE_GROUPS:
        for column in group.column_order:
            assert group.use_case_of(column) is not None, (group.key, column)
