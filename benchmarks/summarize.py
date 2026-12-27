#!/usr/bin/env python3
"""汇总已执行实验的真实收据；本工具不调用模型，不推断缺失成本或成功。"""
from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def validate(record: dict) -> dict:
    if not isinstance(record, dict):
        raise ValueError("每条收据必须是 JSON 对象")
    for field in ("variant", "task_id"):
        if not isinstance(record.get(field), str) or not record[field].strip():
            raise ValueError(f"缺少 {field}")
    if type(record.get("attempt")) is not int or record["attempt"] < 1:
        raise ValueError("attempt 必须是从 1 开始的整数")
    if record.get("goal_verified") not in (True, False, None) or type(record.get("goal_verified")) not in (bool, type(None)):
        raise ValueError("goal_verified 须为 true/false/null")
    if "goal_verified" not in record:
        raise ValueError("必须显式报告 goal_verified；未知使用 null")
    if record["goal_verified"] is True and not str(record.get("acceptance_evidence") or "").strip():
        raise ValueError("目标成功必须附 acceptance_evidence；不能只凭退出码")
    if not _number(record.get("elapsed_seconds")):
        raise ValueError("elapsed_seconds 必须是有限非负实测值")
    for field in ("cost_usd", "human_interventions"):
        value = record.get(field)
        if value is not None and not _number(value):
            raise ValueError(f"{field} 必须是有限非负值或 null")
    interventions = record.get("human_interventions")
    if interventions is not None and type(interventions) is not int:
        raise ValueError("human_interventions 须为整数或 null")
    exit_code = record.get("process_exit_code")
    if exit_code is not None and type(exit_code) is not int:
        raise ValueError("process_exit_code 须为整数或 null")
    return record


_TOKEN_WEIGHTS = {"input": 20, "cacheRead": 2, "cacheWrite": 25, "output": 100}


def _cache_adjusted_token_cost(
    token_totals: dict, cache_read_fraction: int | float
) -> float:
    """Estimate weighted token cost for a cache-read sensitivity fraction."""
    read_input_weight = (
        (1 - cache_read_fraction) * _TOKEN_WEIGHTS["input"]
        + cache_read_fraction * _TOKEN_WEIGHTS["cacheRead"]
    )
    weighted_units = (
        (token_totals["input"] + token_totals["cacheRead"]) * read_input_weight
        + _TOKEN_WEIGHTS["cacheWrite"] * token_totals["cacheWrite"]
        + _TOKEN_WEIGHTS["output"] * token_totals["output"]
    )
    return weighted_units / 20


def _token_totals(attempts):
    """按 variant 汇总总量、首轮量和 Super/Sub 权重；缺失数据不当作零。"""
    totals = {key: 0 for key in _TOKEN_WEIGHTS}
    first_totals = {key: 0 for key in _TOKEN_WEIGHTS}
    incomplete = False
    first_incomplete = False
    split_incomplete = False
    super_weighted_units = 0
    sub_first_weighted_units = 0
    sub_first_incomplete = False
    for record in attempts:
        parts = record.get("token_usage")
        split = record.get("split")
        if split is not None:
            if type(split) is not int or split < 0:
                raise ValueError("split 必须是非负整数或 null")
            if isinstance(parts, list) and split > len(parts):
                raise ValueError("split 不能超过 token_usage 调用列表长度")
        else:
            split_incomplete = True
        if parts is None:
            incomplete = True
            continue
        if not isinstance(parts, list) or not parts:
            raise ValueError("token_usage 必须为非空调用列表或 null")
        for index, part in enumerate(parts):
            if part is None:
                incomplete = True
                continue
            if not isinstance(part, dict):
                raise ValueError("token_usage 每项必须是对象或 null")

            first = part.get("first_turn_usage")
            if first is None:
                first = {}
            elif not isinstance(first, dict):
                raise ValueError("token_usage.first_turn_usage 必须是对象或 null")
            part_weighted_units = 0
            part_complete = True
            part_first_weighted_units = 0
            for key in _TOKEN_WEIGHTS:
                total = part.get(key)
                first_value = first.get(key)
                if total is None:
                    incomplete = True
                    part_complete = False
                elif type(total) is not int or total < 0:
                    raise ValueError(f"token_usage.{key} 必须是非负整数或 null")
                else:
                    totals[key] += total
                    part_weighted_units += _TOKEN_WEIGHTS[key] * total

                if first_value is None:
                    first_incomplete = True
                    if split is not None and index >= split:
                        sub_first_incomplete = True
                elif type(first_value) is not int or first_value < 0:
                    raise ValueError(
                        f"token_usage.first_turn_usage.{key} 必须是非负整数或 null"
                    )
                else:
                    if total is not None and first_value > total:
                        raise ValueError(
                            "token_usage.first_turn_usage 不能超过同一调用的 token_usage"
                        )
                    first_totals[key] += first_value
                    part_first_weighted_units += _TOKEN_WEIGHTS[key] * first_value

            if split is not None and part_complete:
                if index < split:
                    super_weighted_units += part_weighted_units
                else:
                    sub_first_weighted_units += part_first_weighted_units

    if incomplete:
        return None, None, None, None, None
    if first_incomplete:
        first_result = later_result = None
    else:
        first_result = first_totals
        later_result = {
            key: totals[key] - first_totals[key]
            for key in _TOKEN_WEIGHTS
        }
    super_result = None if split_incomplete else super_weighted_units
    sub_first_result = (
        None
        if split_incomplete or sub_first_incomplete
        else sub_first_weighted_units
    )
    return totals, first_result, later_result, super_result, sub_first_result


def summarize(records: list[dict]) -> dict:
    variants = defaultdict(list)
    seen = set()
    for item in records:
        row = validate(item)
        identity = (row["variant"], row["task_id"], row["attempt"])
        if identity in seen:
            raise ValueError(f"重复收据：{identity}")
        seen.add(identity)
        variants[row["variant"]].append(row)
    results = {}
    for variant, attempts in sorted(variants.items()):
        tasks = defaultdict(list)
        for row in attempts:
            tasks[row["task_id"]].append(row)
        succeeded = unknown = repeated_failures = 0
        first_attempt_successes = retry_attempts = 0
        for rows in tasks.values():
            rows.sort(key=lambda row: row["attempt"])
            if any(row["goal_verified"] is True for row in rows):
                succeeded += 1
            elif rows[-1]["goal_verified"] is None:
                unknown += 1
            previous_failure = False
            for row in rows:
                if row["attempt"] == 1 and row["goal_verified"] is True:
                    first_attempt_successes += 1
                if row["attempt"] > 1:
                    retry_attempts += 1
                if previous_failure and row["goal_verified"] is False:
                    repeated_failures += 1
                previous_failure = row["goal_verified"] is False
        costs_known = all(row.get("cost_usd") is not None for row in attempts)
        interventions_known = all(row.get("human_interventions") is not None for row in attempts)
        cost = sum(row["cost_usd"] for row in attempts) if costs_known else None
        (
            token_totals,
            first_turn_token_totals,
            later_turn_token_totals,
            super_weighted_units,
            sub_first_weighted_units,
        ) = _token_totals(attempts)
        weighted_units = None if token_totals is None else sum(
            _TOKEN_WEIGHTS[key] * token_totals[key] for key in _TOKEN_WEIGHTS
        )
        weighted = None if weighted_units is None else weighted_units / 20
        super_weighted_tokens = None if super_weighted_units is None else super_weighted_units / 20
        sub_weighted_tokens = (
            None
            if super_weighted_units is None
            else (weighted_units - super_weighted_units) / 20
        )
        sub_first_weighted_tokens = (
            None
            if sub_first_weighted_units is None
            else sub_first_weighted_units / 20
        )
        sub_later_weighted_tokens = (
            None
            if sub_first_weighted_units is None or super_weighted_units is None
            else (weighted_units - super_weighted_units - sub_first_weighted_units) / 20
        )
        elapsed = sum(row["elapsed_seconds"] for row in attempts)
        results[variant] = {
            "tasks": len(tasks), "attempts": len(attempts),
            "successful_tasks": succeeded, "unknown_tasks": unknown,
            "first_attempt_successes": first_attempt_successes,
            "retry_attempts": retry_attempts,
            "task_success_rate": succeeded / len(tasks) if not unknown else None,
            "token_totals": token_totals,
            "first_turn_token_totals": first_turn_token_totals,
            "later_turn_token_totals": later_turn_token_totals,
            "weighted_tokens": weighted,
            "super_weighted_tokens": super_weighted_tokens,
            "sub_weighted_tokens": sub_weighted_tokens,
            "sub_first_turn_weighted_tokens": sub_first_weighted_tokens,
            "sub_later_turn_weighted_tokens": sub_later_weighted_tokens,
            "weighted_tokens_per_successful_task": (
                weighted / succeeded if weighted is not None and succeeded and not unknown else None
            ),
            "total_cost_usd": cost,
            "cost_per_successful_task_usd": cost / succeeded if cost is not None and succeeded else None,
            "total_attempt_seconds": elapsed,
            "seconds_per_successful_task": elapsed / succeeded if succeeded else None,
            "human_interventions": sum(row["human_interventions"] for row in attempts) if interventions_known else None,
            "repeated_failure_count": repeated_failures,
            "repeated_failure_rate_per_attempt": repeated_failures / len(attempts),
            "nonzero_process_exits": sum(row.get("process_exit_code") not in (None, 0) for row in attempts),
            "cost_complete": costs_known,
        }
    return {
        "schema": "agentos.benchmark-summary/1", "variants": results,
        "interpretation": "仅汇总输入收据；没有运行基准、验证证据真实性或证明因果收益。耗时为所有尝试耗时之和，不是并行墙钟吞吐量。",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipts", type=Path, help="人工审阅过的 JSONL 实验收据")
    args = parser.parse_args(argv)
    try:
        records = []
        with args.receipts.open(encoding="utf-8") as file:
            for number, line in enumerate(file, 1):
                if not line.strip():
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    raise ValueError(f"第 {number} 行不是有效 JSON") from exc
        print(json.dumps(summarize(records), ensure_ascii=False, indent=2, allow_nan=False))
    except (OSError, ValueError) as exc:
        parser.exit(2, f"无法汇总：{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
