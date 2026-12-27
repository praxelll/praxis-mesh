import math

import pytest

from benchmarks.paired import cache_savings_range, compare


def _receipt(
    variant,
    task_id,
    *,
    attempt=1,
    goal_verified=True,
    input_tokens=10,
    cache_read_tokens=0,
    cache_write_tokens=0,
    output_tokens=0,
    cost_usd=None,
):
    return {
        "variant": variant,
        "task_id": task_id,
        "attempt": attempt,
        "goal_verified": goal_verified,
        "acceptance_evidence": "verified" if goal_verified is True else "",
        "elapsed_seconds": 1,
        "cost_usd": cost_usd,
        "token_usage": (
            None
            if input_tokens is None
            else [{
                "input": input_tokens,
                "cacheRead": cache_read_tokens,
                "cacheWrite": cache_write_tokens,
                "output": output_tokens,
            }]
        ),
    }


def test_compare_applies_cache_read_fraction_to_both_costs():
    records = [
        _receipt("baseline", "task-1", input_tokens=10),
        _receipt("candidate", "task-1", input_tokens=0, cache_read_tokens=10),
    ]

    assert compare(records, "baseline", "candidate")["savings_fraction"] == 0.9
    assert compare(
        records, "baseline", "candidate", cache_read_fraction=0.8
    )["savings_fraction"] == 0


def test_compare_cache_adjusted_cost_includes_failed_retries_and_all_token_types():
    records = [
        _receipt(
            "baseline", "task-1", goal_verified=False,
            input_tokens=4, cache_read_tokens=1,
            cache_write_tokens=1, output_tokens=1,
        ),
        _receipt(
            "baseline", "task-1", attempt=2,
            input_tokens=5, cache_write_tokens=1, output_tokens=1,
        ),
        _receipt(
            "candidate", "task-1", goal_verified=False,
            input_tokens=2, cache_read_tokens=1,
        ),
        _receipt(
            "candidate", "task-1", attempt=2,
            input_tokens=2, cache_write_tokens=1, output_tokens=1,
        ),
    ]

    assert compare(
        records, "baseline", "candidate", cache_read_fraction=0.5
    )["savings_fraction"] == 0.5


def test_compare_uses_retries_and_ignores_unrelated_variants():
    records = [
        _receipt("baseline", "task-1", goal_verified=False, input_tokens=10),
        _receipt("baseline", "task-1", attempt=2, input_tokens=20),
        _receipt("candidate", "task-1", input_tokens=15),
        _receipt("unrelated", "task-1", input_tokens=999),
    ]

    assert compare(records, "baseline", "candidate") == {
        "tasks": 1,
        "baseline_successes": 1,
        "candidate_successes": 1,
        "savings_fraction": 0.5,
    }


def test_compare_ignores_a_well_attributed_third_group():
    records = [
        _receipt("baseline", "task-1"),
        _receipt("candidate", "task-1"),
        {"variant": "other"},
    ]

    assert compare(records, "baseline", "candidate")["savings_fraction"] == 0


@pytest.mark.parametrize("goal_verified", [False, None])
def test_compare_returns_none_for_failed_or_unknown_status(goal_verified):
    records = [
        _receipt("baseline", "task-1", goal_verified=goal_verified),
        _receipt("candidate", "task-1"),
    ]

    assert compare(records, "baseline", "candidate")["savings_fraction"] is None


def test_compare_returns_none_when_token_cost_is_unknown_or_baseline_is_zero():
    unknown = [
        _receipt("baseline", "task-1", input_tokens=None),
        _receipt("candidate", "task-1"),
    ]
    zero = [
        _receipt("baseline", "task-1", input_tokens=0),
        _receipt("candidate", "task-1", input_tokens=0),
    ]

    assert compare(unknown, "baseline", "candidate")["savings_fraction"] is None
    assert compare(
        unknown, "baseline", "candidate", cache_read_fraction=0.8
    )["savings_fraction"] is None
    assert compare(zero, "baseline", "candidate")["savings_fraction"] is None


@pytest.mark.parametrize(
    "invalid_fraction",
    [True, False, math.nan, math.inf, -math.inf, -0.1, 1.1, 10**400, "0.8"],
)
def test_compare_rejects_invalid_cache_read_fraction(invalid_fraction):
    records = [_receipt("baseline", "task-1"), _receipt("candidate", "task-1")]

    with pytest.raises(ValueError):
        compare(records, "baseline", "candidate", cache_read_fraction=invalid_fraction)


def test_compare_cache_adjusted_cost_uses_real_receipt_totals():
    records = [
        _receipt("baseline", "task-1", input_tokens=10, output_tokens=1),
        _receipt("candidate", "task-1", input_tokens=0, cache_read_tokens=10),
    ]

    assert compare(
        records, "baseline", "candidate", cache_read_fraction=0.5
    )["savings_fraction"] == pytest.approx(5 / 10.5)
    assert compare(
        records, "baseline", "candidate", cache_read_fraction=1
    )["savings_fraction"] == pytest.approx(5 / 6)


def test_compare_cache_sensitivity_includes_unbalanced_retry_writes():
    records = [
        _receipt(
            "baseline", "task-1", goal_verified=False,
            input_tokens=10, cache_write_tokens=2, output_tokens=3,
        ),
        _receipt(
            "baseline", "task-1", attempt=2,
            input_tokens=20, cache_write_tokens=4, output_tokens=6,
        ),
        _receipt(
            "candidate", "task-1",
            input_tokens=15, cache_write_tokens=1, output_tokens=2,
        ),
    ]

    assert compare(
        records, "baseline", "candidate", cache_read_fraction=0.5
    )["savings_fraction"] == pytest.approx(49.5 / 69)


def test_compare_allows_unknown_usd_cost_when_token_cost_is_known():
    records = [
        _receipt("baseline", "task-1", input_tokens=10, cost_usd=None),
        _receipt("candidate", "task-1", input_tokens=5, cost_usd=None),
    ]

    assert compare(records, "baseline", "candidate")["savings_fraction"] == 0.5


def test_compare_can_report_negative_savings():
    records = [
        _receipt("baseline", "task-1", input_tokens=10),
        _receipt("candidate", "task-1", input_tokens=20),
    ]

    assert compare(records, "baseline", "candidate")["savings_fraction"] == -1


def test_cache_savings_range_uses_real_cache_endpoints_and_sorts():
    records = [
        _receipt("baseline", "task-1", goal_verified=False, input_tokens=4),
        _receipt("baseline", "task-1", attempt=2, input_tokens=6),
        _receipt("candidate", "task-1", input_tokens=0, output_tokens=1),
    ]

    assert cache_savings_range(records, "baseline", "candidate") == (-4, 0.5)
    assert cache_savings_range(records, "candidate", "baseline") == (-1, 0.8)


def test_cache_savings_range_returns_none_for_unknown_cost():
    records = [
        _receipt("baseline", "task-1", input_tokens=None),
        _receipt("candidate", "task-1"),
    ]

    assert cache_savings_range(records, "baseline", "candidate") is None


def test_cache_savings_range_propagates_task_mismatch():
    records = [
        _receipt("baseline", "task-1"),
        _receipt("candidate", "task-2"),
    ]

    with pytest.raises(ValueError, match="task_id"):
        cache_savings_range(records, "baseline", "candidate")


def test_compare_does_not_count_a_failed_task_among_multiple_tasks():
    records = [
        _receipt("baseline", "task-1"),
        _receipt("baseline", "task-2", goal_verified=False),
        _receipt("candidate", "task-1"),
        _receipt("candidate", "task-2"),
    ]

    result = compare(records, "baseline", "candidate")

    assert result["tasks"] == 2
    assert result["baseline_successes"] == 1
    assert result["candidate_successes"] == 2
    assert result["savings_fraction"] is None


@pytest.mark.parametrize(
    "bad_record",
    [None, {}, {"variant": None}, {"variant": ""}, {"variant": 1}],
)
def test_compare_rejects_rows_without_a_nonempty_variant(bad_record):
    records = [_receipt("baseline", "task-1"), _receipt("candidate", "task-1"), bad_record]

    with pytest.raises(ValueError):
        compare(records, "baseline", "candidate")


def test_compare_rejects_same_name_missing_group_mismatched_tasks_and_duplicates():
    with pytest.raises(ValueError):
        compare([_receipt("same", "task-1")], "same", "same")

    with pytest.raises(ValueError):
        compare([_receipt("baseline", "task-1")], "baseline", "candidate")

    with pytest.raises(ValueError):
        compare(
            [_receipt("baseline", "task-1"), _receipt("candidate", "task-2")],
            "baseline",
            "candidate",
        )

    duplicate = _receipt("baseline", "task-1")
    with pytest.raises(ValueError):
        compare(
            [duplicate, duplicate.copy(), _receipt("candidate", "task-1")],
            "baseline",
            "candidate",
        )
