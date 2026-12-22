"""Telling apart why a group's time information could not be read"""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest
from esmporium.db import enrichment_to_database
from esmporium.requirements import MissingTimeFact

from local.report import COULDNT_REASONS
from local.snapshots import (
    NODE_NOT_SERVING_TEXT,
    OVER_BUDGET_TEXT,
    EnrichmentCause,
    enrichment_cause,
)

CHILD, PARENT = 8648, 13122


def group(missing=MissingTimeFact.BRANCH_POINT, status="needs_enrichment"):
    return SimpleNamespace(
        status=SimpleNamespace(value=status),
        enrich_by_id_inputs=(
            SimpleNamespace(dataset_version_id=CHILD, missing=missing),
        ),
    )


def parent_of(version_id: int) -> int | None:
    return PARENT if version_id == CHILD else None


@pytest.mark.parametrize(
    ("project", "failures", "expected"),
    [
        pytest.param(
            "CMIP6",
            {PARENT: NODE_NOT_SERVING_TEXT},
            EnrichmentCause.NODE_NOT_SERVING,
            id="parent-node-down",
        ),
        pytest.param(
            "CMIP6",
            {CHILD: f"reading a header needed more than ... {OVER_BUDGET_TEXT}"},
            EnrichmentCause.HEADER_TOO_LARGE,
            id="child-over-budget",
        ),
        pytest.param(
            "CMIP5", {}, EnrichmentCause.CMIP5_BRANCH_UNITS, id="cmip5-branch"
        ),
        pytest.param("CMIP6", {}, None, id="unknown"),
        pytest.param("CMIP6", {999: NODE_NOT_SERVING_TEXT}, None, id="someone-else"),
    ],
)
def test_enrichment_cause(project, failures, expected):
    assert enrichment_cause(group(), project, failures, parent_of) == expected


def test_only_waiting_groups_get_a_cause():
    waiting_on_parents = group(status="needs_find_parents")
    assert (
        enrichment_cause(waiting_on_parents, "CMIP5", {CHILD: "x"}, parent_of) is None
    )


def test_cmip5_needs_a_branch_point_to_blame_its_units():
    assert (
        enrichment_cause(
            group(missing=MissingTimeFact.TIME_RANGE), "CMIP5", {}, parent_of
        )
        is None
    )


def test_every_cause_is_worded_in_the_email():
    assert {cause.value for cause in EnrichmentCause} <= set(COULDNT_REASONS)


def test_esmporium_still_words_its_failures_this_way():
    """If this fails, esmporium reworded them: update the texts in snapshots.py"""
    source = inspect.getsource(enrichment_to_database)
    assert NODE_NOT_SERVING_TEXT in source
    assert OVER_BUDGET_TEXT in source
