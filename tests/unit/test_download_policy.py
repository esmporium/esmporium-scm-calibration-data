"""
Tests of the download retry policy, which is pure: no network, no disk
"""

import datetime

from local.downloading import (
    ATTENTION_AFTER_DAYS,
    ATTENTION_AFTER_ROUNDS,
    BACKOFF,
    Outcome,
    apply_outcome,
    may_try,
    routes_key,
)

T0 = datetime.datetime(2026, 12, 21, 21, 0, tzinfo=datetime.UTC)
ROUTES = ("https://a.example/f.nc", "https://b.example/f.nc")


def failed(permanent=False, routes=ROUTES):
    return Outcome(
        file_id=1,
        succeeded=False,
        permanent=permanent,
        reason="timeout: read timed out",
        data_nodes=("a.example",),
        routes=routes,
    )


def test_success_needs_no_policy():
    assert (
        apply_outcome(None, Outcome(file_id=1, succeeded=True, permanent=False), T0)
        is None
    )


def test_first_temporary_failure_waits_then_may_try():
    retry = apply_outcome(None, failed(), T0)

    assert retry.failed_rounds == 1
    assert not retry.needs_attention
    assert retry.next_attempt_after == T0 + BACKOFF[0]
    assert not may_try(retry, routes_key(ROUTES), T0)
    assert may_try(retry, routes_key(ROUTES), T0 + BACKOFF[0])


def test_backoff_grows_and_stops_growing():
    retry, now = None, T0
    for rounds in range(1, len(BACKOFF) + 3):
        retry = apply_outcome(retry, failed(), now)
        expected = BACKOFF[min(rounds, len(BACKOFF)) - 1]
        assert retry.next_attempt_after == now + expected
        now += datetime.timedelta(minutes=1)


def test_permanent_failure_needs_attention_at_once():
    retry = apply_outcome(None, failed(permanent=True), T0)

    assert retry.needs_attention
    assert not may_try(retry, routes_key(ROUTES), T0 + datetime.timedelta(days=30))


def test_many_rounds_quickly_is_not_enough_for_attention():
    # A node down for an afternoon: many failed rounds, but not over enough days.
    retry, now = None, T0
    for _ in range(ATTENTION_AFTER_ROUNDS * 2):
        retry = apply_outcome(retry, failed(), now)
        now += datetime.timedelta(hours=1)

    assert not retry.needs_attention


def test_enough_rounds_over_enough_days_needs_attention():
    retry, now = None, T0
    step = datetime.timedelta(days=ATTENTION_AFTER_DAYS) / (ATTENTION_AFTER_ROUNDS - 1)
    for _ in range(ATTENTION_AFTER_ROUNDS):
        retry = apply_outcome(retry, failed(), now)
        now += step

    assert retry.needs_attention


def test_new_routes_give_a_file_needing_attention_another_chance():
    retry = apply_outcome(None, failed(permanent=True), T0)

    assert not may_try(retry, routes_key(ROUTES), T0)
    assert may_try(retry, routes_key((*ROUTES, "https://c.example/f.nc")), T0)


def test_routes_key_ignores_order():
    assert routes_key(ROUTES) == routes_key(reversed(ROUTES))


def test_data_nodes_accumulate():
    retry = apply_outcome(None, failed(), T0)
    retry = apply_outcome(
        retry,
        Outcome(file_id=1, succeeded=False, permanent=False, data_nodes=("b.example",)),
        T0 + BACKOFF[0],
    )

    assert retry.data_nodes == '["a.example", "b.example"]'
