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
    assert result([receipt(token_usage=[zero]), receipt(2, token_usage=missing)])["token_totals"] is None
    assert result([receipt(token_usage=[zero]), receipt(2, token_usage=missing)])["weighted_tokens"] is None


def test_missing_usage_does_not_skip_later_invalid_usage():
    with pytest.raises(ValueError, match="token_usage"):
        result([receipt(token_usage=[{}]), receipt(2, token_usage=[{"input": False}])])


def test_weighted_tokens_divide_once_after_variant_aggregation():
    usage = {"input": 0, "cacheRead": 1, "cacheWrite": 0, "output": 0}
    value = result([receipt(1, token_usage=[usage]), receipt(2, token_usage=[usage]),
                    receipt(3, token_usage=[usage])])
    assert value["token_totals"] == {"input": 0, "cacheRead": 3, "cacheWrite": 0, "output": 0}
    assert value["weighted_tokens"] == 0.3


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
