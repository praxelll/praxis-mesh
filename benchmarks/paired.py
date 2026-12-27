"""Compare two benchmark variants using the repository receipt summarizer."""
from __future__ import annotations

from .summarize import _cache_adjusted_token_cost, summarize


def compare(
    records: list[dict], baseline: str, candidate: str, *,
    cache_read_fraction: int | float | None = None,
) -> dict:
    """Compare variants and optionally estimate cache-read sensitivity.

    Records for other variants are intentionally ignored.  Validation,
    duplicate detection, retry aggregation, and token completeness are
    delegated to :func:`summarize` for the two selected variants.  A supplied
    cache-read fraction is a sensitivity estimate, not a measured cost.
    """
    if cache_read_fraction is not None and (
        type(cache_read_fraction) not in (int, float)
        or not 0 <= cache_read_fraction <= 1
    ):
        raise ValueError("cache_read_fraction 必须是 0 到 1 之间的 int 或 float")
    if not isinstance(records, list):
        raise ValueError("records 必须是 list")
    if not isinstance(baseline, str) or not isinstance(candidate, str):
        raise ValueError("variant 名称必须是字符串")
    if baseline == candidate:
        raise ValueError("baseline 和 candidate 不能同名")

    selected = []
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("每条收据必须是 JSON 对象")
        variant = record.get("variant")
        if not isinstance(variant, str) or not variant.strip():
            raise ValueError("缺少 variant")
        if variant in (baseline, candidate):
            selected.append(record)
    summary = summarize(selected)
    variants = summary["variants"]
    if baseline not in variants or candidate not in variants:
        raise ValueError("baseline 和 candidate 必须各有收据")

    baseline_summary = variants[baseline]
    candidate_summary = variants[candidate]
    baseline_tasks = _task_ids(selected, baseline)
    candidate_tasks = _task_ids(selected, candidate)
    if baseline_tasks != candidate_tasks:
        raise ValueError("baseline 和 candidate 的 task_id 集合必须一致")

    baseline_cost = _token_cost(baseline_summary, cache_read_fraction)
    candidate_cost = _token_cost(candidate_summary, cache_read_fraction)
    savings_fraction = None
    if (
        baseline_summary["successful_tasks"] == len(baseline_tasks)
        and candidate_summary["successful_tasks"] == len(candidate_tasks)
        and baseline_cost is not None
        and candidate_cost is not None
        and baseline_cost > 0
    ):
        savings_fraction = 1 - candidate_cost / baseline_cost
    return {
        "tasks": len(baseline_tasks),
        "baseline_successes": baseline_summary["successful_tasks"],
        "candidate_successes": candidate_summary["successful_tasks"],
        "savings_fraction": savings_fraction,
    }


def cache_savings_range(
    records: list[dict], baseline: str, candidate: str,
) -> tuple[float, float] | None:
    """Return the sorted cache-read sensitivity range for a comparison."""
    at_zero = compare(records, baseline, candidate, cache_read_fraction=0)[
        "savings_fraction"
    ]
    at_one = compare(records, baseline, candidate, cache_read_fraction=1)[
        "savings_fraction"
    ]
    if at_zero is None or at_one is None:
        return None
    return tuple(sorted((at_zero, at_one)))


def _task_ids(records: list[dict], variant: str) -> set[str]:
    return {record["task_id"] for record in records if record["variant"] == variant}


def _token_cost(summary: dict, cache_read_fraction) -> float | None:
    if cache_read_fraction is None:
        return summary["weighted_tokens"]
    totals = summary["token_totals"]
    if totals is None:
        return None
    return _cache_adjusted_token_cost(totals, cache_read_fraction)
