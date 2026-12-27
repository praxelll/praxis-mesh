from pathlib import Path
import importlib.util

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("benchmark_summary", ROOT / "benchmarks/summarize.py")
metrics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(metrics)


def receipt(attempt=1, success=True, cost=1, **kwargs):
    return {"variant": "baseline", "task_id": "case-1", "attempt": attempt,
            "goal_verified": success, "acceptance_evidence": "fixture:assertions",
            "elapsed_seconds": 2, "cost_usd": cost, "human_interventions": 0,
            "process_exit_code": 0, **kwargs}


def result(rows):
    return metrics.summarize(rows)["variants"]["baseline"]


def test_failed_attempts_count_toward_cost_and_time():
    value = result([receipt(1, False, 2), receipt(2, True, 3)])
    assert value["task_success_rate"] == 1
    assert value["cost_per_successful_task_usd"] == 5
    assert value["seconds_per_successful_task"] == 4


def test_weighted_tokens_include_all_workers_and_failed_attempts_not_usd():
    call = dict(input=10, cacheRead=20, cacheWrite=3, output=4, totalTokens=37, reasoning=2)
    value = result([receipt(1, False, token_usage=[call]), receipt(2, token_usage=[call, call]),
                    receipt(task_id="other", token_usage=[call])])
    assert value["token_totals"] == {"input": 40, "cacheRead": 80, "cacheWrite": 12, "output": 16}
    assert value["weighted_tokens"] == 143
    assert value["weighted_tokens_per_successful_task"] == 71.5
    assert value["total_cost_usd"] == 3
    assert result([receipt(success=False, token_usage=[call])])["weighted_tokens_per_successful_task"] is None
    unknown = result([receipt(token_usage=[call]), receipt(task_id="other", success=None, token_usage=[call])])
    assert unknown["weighted_tokens_per_successful_task"] is None


@pytest.mark.parametrize("missing", [None, [None], [{}], [dict(input=2, cacheRead=2, output=1)]])
def test_missing_token_usage_is_not_zero(missing):
    zero = dict(input=0, cacheRead=0, cacheWrite=0, output=0)
    value = result([receipt(token_usage=[zero])])
    assert value["token_totals"] == {"input": 0, "cacheRead": 0, "cacheWrite": 0, "output": 0}
    assert value["weighted_tokens_per_successful_task"] == 0
    value = result([receipt(token_usage=[zero]), receipt(2, token_usage=missing)])
    assert value["token_totals"] is None
    assert value["weighted_tokens"] is None
    assert value["first_turn_token_totals"] is None
    assert value["later_turn_token_totals"] is None


def test_missing_usage_does_not_skip_later_invalid_usage():
    with pytest.raises(ValueError, match="token_usage"):
        result([receipt(token_usage=[{}]), receipt(2, token_usage=[{"input": False}])])


def test_first_turn_token_totals_split_attempt_totals_without_double_counting():
    first_attempt_total = {"input": 100, "cacheRead": 10, "cacheWrite": 2, "output": 5}
    first_attempt_first = {"input": 40, "cacheRead": 4, "cacheWrite": 1, "output": 2}
    second_attempt_total = {"input": 20, "cacheRead": 2, "cacheWrite": 1, "output": 3}
    value = result([
        receipt(1, False, token_usage=[
            dict(first_attempt_total, first_turn_usage=first_attempt_first),
            dict({"input": 50, "cacheRead": 5, "cacheWrite": 0, "output": 1},
                 first_turn_usage={"input": 20, "cacheRead": 2, "cacheWrite": 0, "output": 1}),
        ]),
        receipt(2, True, token_usage=[dict(second_attempt_total,
                                           first_turn_usage=second_attempt_total)]),
    ])
    assert value["token_totals"] == {"input": 170, "cacheRead": 17, "cacheWrite": 3, "output": 9}
    assert value["first_turn_token_totals"] == {"input": 80, "cacheRead": 8, "cacheWrite": 2, "output": 6}
    assert value["later_turn_token_totals"] == {"input": 90, "cacheRead": 9, "cacheWrite": 1, "output": 3}
    assert value["weighted_tokens"] == pytest.approx(220.45)


def test_single_round_first_turn_totals_leave_zero_later_turn_totals():
    total = {"input": 100, "cacheRead": 10, "cacheWrite": 2, "output": 5}
    value = result([receipt(token_usage=[dict(total, first_turn_usage=total)])])
    assert value["token_totals"] == total
    assert value["first_turn_token_totals"] == total
    assert value["later_turn_token_totals"] == {key: 0 for key in total}


@pytest.mark.parametrize(
    "first_turn_usage",
    [
        None,
        {},
        {"input": 40},
        {"input": 40, "cacheRead": None, "cacheWrite": 1, "output": 2},
    ],
)
def test_first_turn_totals_unknown_keeps_complete_total_metrics(first_turn_usage):
    total = {"input": 100, "cacheRead": 10, "cacheWrite": 2, "output": 5}
    value = result([receipt(token_usage=[dict(total, first_turn_usage=first_turn_usage)])])
    assert value["token_totals"] == total
    assert value["weighted_tokens"] == pytest.approx(128.5)
    assert value["first_turn_token_totals"] is None
    assert value["later_turn_token_totals"] is None


@pytest.mark.parametrize("bad_first_turn_usage", [
    ["not-a-dict"],
    {"input": False, "cacheRead": 1, "cacheWrite": 0, "output": 1},
    {"input": 1.0, "cacheRead": 1, "cacheWrite": 0, "output": 1},
    {"input": -1, "cacheRead": 1, "cacheWrite": 0, "output": 1},
    {"input": 11, "cacheRead": 1, "cacheWrite": 0, "output": 1},
])
def test_invalid_first_turn_usage_rejected(bad_first_turn_usage):
    total = {"input": 10, "cacheRead": 2, "cacheWrite": 1, "output": 3}
    with pytest.raises(ValueError, match="token_usage"):
        result([receipt(token_usage=[dict(total, first_turn_usage=bad_first_turn_usage)])])


@pytest.mark.parametrize("key", ["input", "cacheRead", "cacheWrite", "output"])
def test_first_turn_component_cannot_exceed_attempt_total(key):
    total = {"input": 10, "cacheRead": 2, "cacheWrite": 1, "output": 3}
    first_turn = dict(total)
    first_turn[key] += 1
    with pytest.raises(ValueError, match="token_usage"):
        result([receipt(token_usage=[dict(total, first_turn_usage=first_turn)])])


def test_unknown_first_turn_usage_does_not_skip_later_invalid_usage():
    total = {"input": 10, "cacheRead": 2, "cacheWrite": 1, "output": 3}
    with pytest.raises(ValueError, match="token_usage"):
        result([
            receipt(token_usage=[dict(total, first_turn_usage=None)]),
            receipt(2, token_usage=[dict(total, first_turn_usage={"input": False, "cacheRead": 1,
                                                                 "cacheWrite": 0, "output": 1})]),
        ])


def test_missing_total_usage_leaves_first_turn_totals_unknown():
    value = result([receipt(token_usage=None)])
    assert value["token_totals"] is None
    assert value["weighted_tokens"] is None
    assert value["first_turn_token_totals"] is None
    assert value["later_turn_token_totals"] is None


def test_missing_first_turn_usage_keeps_complete_total_metrics():
    total = {"input": 100, "cacheRead": 10, "cacheWrite": 2, "output": 5}
    value = result([receipt(token_usage=[total])])
    assert value["token_totals"] == total
    assert value["weighted_tokens"] == pytest.approx(128.5)
    assert value["first_turn_token_totals"] is None
    assert value["later_turn_token_totals"] is None


def test_weighted_tokens_divide_once_after_variant_aggregation():
    usage = {"input": 0, "cacheRead": 1, "cacheWrite": 0, "output": 0}
    value = result([receipt(1, token_usage=[usage]), receipt(2, token_usage=[usage]),
                    receipt(3, token_usage=[usage])])
    assert value["token_totals"] == {"input": 0, "cacheRead": 3, "cacheWrite": 0, "output": 0}
    assert value["weighted_tokens"] == 0.3


def test_split_weighted_tokens_include_failed_retry_and_call_partition():
    usage = {"input": 0, "cacheRead": 1, "cacheWrite": 0, "output": 0}
    value = result([
        receipt(1, False, token_usage=[usage, usage], split=1),
        receipt(2, True, token_usage=[usage], split=1),
    ])
    assert value["weighted_tokens"] == 0.3
    assert value["super_weighted_tokens"] == 0.2
    assert value["sub_weighted_tokens"] == 0.1


def test_split_weighted_tokens_use_all_components_and_preserve_first_turn_totals():
    usage = {"input": 1, "cacheRead": 2, "cacheWrite": 3, "output": 4}
    call = dict(usage, first_turn_usage=usage)
    value = result([receipt(token_usage=[call, call], split=1)])
    assert value["token_totals"] == {key: value * 2 for key, value in usage.items()}
    assert value["first_turn_token_totals"] == value["token_totals"]
    assert value["later_turn_token_totals"] == {key: 0 for key in usage}
    assert value["weighted_tokens"] == pytest.approx(49.9)
    assert value["super_weighted_tokens"] == pytest.approx(24.95)
    assert value["sub_weighted_tokens"] == pytest.approx(24.95)


def test_split_weighted_tokens_support_all_calls_on_one_side():
    usage = {"input": 0, "cacheRead": 1, "cacheWrite": 0, "output": 0}
    value = result([receipt(token_usage=[usage, usage], split=2)])
    assert value["super_weighted_tokens"] == 0.2
    assert value["sub_weighted_tokens"] == 0
    value = result([receipt(token_usage=[usage, usage], split=0)])
    assert value["super_weighted_tokens"] == 0
    assert value["sub_weighted_tokens"] == 0.2


def test_split_weighted_tokens_are_unknown_when_split_is_missing():
    usage = {"input": 0, "cacheRead": 1, "cacheWrite": 0, "output": 0}
    value = result([receipt(token_usage=[usage])])
    assert value["weighted_tokens"] == 0.1
    assert value["super_weighted_tokens"] is None
    assert value["sub_weighted_tokens"] is None


def test_missing_split_does_not_skip_later_invalid_split():
    usage = {"input": 0, "cacheRead": 1, "cacheWrite": 0, "output": 0}
    with pytest.raises(ValueError, match="split"):
        result([receipt(token_usage=[usage]), receipt(2, token_usage=[usage], split=-1)])


@pytest.mark.parametrize("split", [True, False, 2])
def test_split_rejects_boolean_and_out_of_range_values(split):
    usage = {"input": 0, "cacheRead": 1, "cacheWrite": 0, "output": 0}
    with pytest.raises(ValueError, match="split"):
        result([receipt(token_usage=[usage], split=split)])


def test_split_weighted_tokens_divide_after_ten_cache_reads():
    usage = {"input": 0, "cacheRead": 1, "cacheWrite": 0, "output": 0}
    value = result([receipt(token_usage=[usage] * 10, split=3)])
    assert value["weighted_tokens"] == 1
    assert value["super_weighted_tokens"] == 0.3
    assert value["sub_weighted_tokens"] == 0.7


@pytest.mark.parametrize("bad", [[], {}, [1], [{"input": False}], [None, {"output": -1}], [{"cacheWrite": 0.5}]])
def test_invalid_usage_rejected(bad):
    with pytest.raises(ValueError, match="token_usage"):
        result([receipt(token_usage=bad)])


def test_missing_cost_is_not_zero():
    value = result([receipt(cost=None)])
    assert value["total_cost_usd"] is None
    assert value["cost_per_successful_task_usd"] is None
    assert value["cost_complete"] is False
    assert result([receipt(cost=0)])["total_cost_usd"] == 0


def test_success_requires_independent_evidence():
    with pytest.raises(ValueError, match="acceptance_evidence"):
        result([receipt(acceptance_evidence="")])
    value = result([receipt(success=False, process_exit_code=0)])
    assert value["successful_tasks"] == 0
    assert value["cost_per_successful_task_usd"] is None


def test_exit_code_does_not_override_verified_goal():
    value = result([receipt(process_exit_code=1)])
    assert value["successful_tasks"] == 1
    assert value["nonzero_process_exits"] == 1


def test_unknown_outcome_is_not_reported_as_failed_or_complete_rate():
    value = result([receipt(success=None)])
    assert value["unknown_tasks"] == 1
    assert value["task_success_rate"] is None


def test_repeated_failure_is_explicitly_per_attempt():
    value = result([receipt(1, False), receipt(2, False), receipt(3, True)])
    assert value["repeated_failure_count"] == 1
    assert value["repeated_failure_rate_per_attempt"] == pytest.approx(1 / 3)


def test_first_attempt_successes_and_retry_attempts_ignore_input_order():
    value = result([
        receipt(2, True, task_id="x"),
        receipt(1, False, task_id="x"),
        receipt(3, False, task_id="y"),
        receipt(1, True, task_id="y"),
        receipt(4, True, task_id="z"),
    ])
    assert value["first_attempt_successes"] == 1
    assert value["retry_attempts"] == 3


def test_unknown_first_attempt_is_not_counted_as_first_attempt_success():
    value = result([
        receipt(1, None, task_id="unknown"),
        receipt(2, True, task_id="unknown"),
    ])
    assert value["first_attempt_successes"] == 0
    assert value["retry_attempts"] == 1


def test_missing_intervention_data_is_unknown():
    assert result([receipt(human_interventions=None)])["human_interventions"] is None


@pytest.mark.parametrize("kwargs", [
    {"elapsed_seconds": True}, {"elapsed_seconds": float("inf")},
    {"cost_usd": -1}, {"cost_usd": float("nan")},
    {"human_interventions": 0.5}, {"goal_verified": 1},
])
def test_invalid_scientific_values_rejected(kwargs):
    with pytest.raises(ValueError):
        result([receipt(**kwargs)])


def test_duplicate_receipt_is_not_double_counted():
    with pytest.raises(ValueError, match="重复收据"):
        result([receipt(), receipt()])


def test_sub_first_and_later_weighted_tokens_include_failed_retry_and_ignore_super_first_turn():
    super_total = {"input": 1, "cacheRead": 2, "cacheWrite": 3, "output": 4}
    sub_total = {"input": 10, "cacheRead": 20, "cacheWrite": 3, "output": 4}
    sub_first = {"input": 2, "cacheRead": 10, "cacheWrite": 1, "output": 1}
    value = result([
        receipt(1, False, token_usage=[super_total, dict(sub_total, first_turn_usage=sub_first)], split=1),
        receipt(2, True, token_usage=[super_total, dict(sub_total, first_turn_usage=sub_first)], split=1),
    ])
    assert value["first_turn_token_totals"] is None
    assert value["sub_first_turn_weighted_tokens"] == 18.5
    assert value["sub_later_turn_weighted_tokens"] == 53


def test_sub_weighted_turns_are_unknown_when_sub_first_turn_is_missing():
    total = {"input": 10, "cacheRead": 20, "cacheWrite": 3, "output": 4}
    value = result([receipt(token_usage=[total, total], split=1)])
    assert value["sub_first_turn_weighted_tokens"] is None
    assert value["sub_later_turn_weighted_tokens"] is None


def test_sub_weighted_turns_are_zero_when_split_has_no_sub_calls():
    total = {"input": 10, "cacheRead": 20, "cacheWrite": 3, "output": 4}
    value = result([receipt(token_usage=[total], split=1)])
    assert value["sub_first_turn_weighted_tokens"] == 0
    assert value["sub_later_turn_weighted_tokens"] == 0


def test_sub_weighted_turns_are_unknown_when_total_or_split_is_incomplete():
    total = {"input": 10, "cacheRead": 20, "cacheWrite": 3, "output": 4}
    values = [
        result([receipt(token_usage=None, split=0)]),
        result([receipt(token_usage=[total])]),
    ]
    for value in values:
        assert value["sub_first_turn_weighted_tokens"] is None
        assert value["sub_later_turn_weighted_tokens"] is None
