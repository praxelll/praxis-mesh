"""Compare two benchmark variants using the repository receipt summarizer."""
from __future__ import annotations

from .summarize import summarize


def compare(records: list[dict], baseline: str, candidate: str) -> dict:
    """Compare matching tasks for *baseline* and *candidate* variants.

    Records for other variants are intentionally ignored.  Validation,
    duplicate detection, retry aggregation, and token completeness are
    delegated to :func:`summarize` for the two selected variants.
    """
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

    baseline_weighted = baseline_summary["weighted_tokens"]
    candidate_weighted = candidate_summary["weighted_tokens"]
    savings_fraction = None
    if (
        baseline_summary["successful_tasks"] == len(baseline_tasks)
        and candidate_summary["successful_tasks"] == len(candidate_tasks)
        and baseline_weighted is not None
        and candidate_weighted is not None
        and baseline_weighted > 0
    ):
        savings_fraction = 1 - candidate_weighted / baseline_weighted

    return {
        "tasks": len(baseline_tasks),
        "baseline_successes": baseline_summary["successful_tasks"],
        "candidate_successes": candidate_summary["successful_tasks"],
        "savings_fraction": savings_fraction,
    }


def _task_ids(records: list[dict], variant: str) -> set[str]:
    return {record["task_id"] for record in records if record["variant"] == variant}
