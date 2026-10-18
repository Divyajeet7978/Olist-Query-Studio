from __future__ import annotations

import json
import math
from pathlib import Path
from time import perf_counter
from typing import Any

from app.config import Settings
from app.models import EvaluationCaseResult
from app.query_pipeline import generate_and_run

BENCHMARK_PATH = Path(__file__).resolve().parents[1] / "olist_benchmarks.json"


def _equal_value(actual: Any, expected: Any, tolerance: float) -> bool:
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        if not isinstance(actual, (int, float)) or isinstance(actual, bool):
            return False
        return math.isclose(
            float(actual),
            float(expected),
            rel_tol=tolerance,
            abs_tol=tolerance,
        )
    if isinstance(expected, dict):
        return isinstance(actual, dict) and _equal_rows(
            [actual], [expected], tolerance
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(
                _equal_value(actual_item, expected_item, tolerance)
                for actual_item, expected_item in zip(actual, expected)
            )
        )
    return type(actual) is type(expected) and actual == expected


def _equal_rows(
    actual_rows: list[dict[str, Any]],
    expected_rows: list[dict[str, Any]],
    tolerance: float,
    ordered: bool = False,
) -> bool:
    if len(actual_rows) != len(expected_rows):
        return False

    def values_match(actual: dict[str, Any], expected: dict[str, Any]) -> bool:
        if len(actual) != len(expected):
            return False
        unmatched = list(actual.values())
        for expected_value in expected.values():
            match_index = next(
                (
                    index
                    for index, actual_value in enumerate(unmatched)
                    if _equal_value(actual_value, expected_value, tolerance)
                ),
                None,
            )
            if match_index is None:
                return False
            unmatched.pop(match_index)
        return not unmatched

    if ordered:
        return all(
            values_match(actual, expected)
            for actual, expected in zip(actual_rows, expected_rows)
        )

    unmatched = list(expected_rows)
    for actual in actual_rows:
        match_index = next(
            (
                index
                for index, expected in enumerate(unmatched)
                if values_match(actual, expected)
            ),
            None,
        )
        if match_index is None:
            return False
        unmatched.pop(match_index)
    return not unmatched


def _load_cases(limit: int) -> list[dict[str, Any]]:
    with BENCHMARK_PATH.open(encoding="utf-8") as benchmark_file:
        return json.load(benchmark_file)["cases"][:limit]


def evaluate_benchmarks(
    limit: int, settings: Settings, max_attempts: int = 2
) -> list[EvaluationCaseResult]:
    results: list[EvaluationCaseResult] = []
    for case in _load_cases(limit):
        started_at = perf_counter()
        expected_status = case.get("expectedStatus", "query")
        generated_cypher: str | None = None
        generation_success = False
        execution_success = False
        correct = False
        error: str | None = None
        attempts = []
        try:
            execution = generate_and_run(case["question"], settings, max_attempts)
            attempts = execution.attempts
            generated = execution.generated
            if expected_status != "query":
                # Graded on declining the request; nothing is meant to run.
                generation_success = True
                correct = generated.status == expected_status
                if not correct:
                    generated_cypher = execution.cypher or generated.cypher or None
                    raise ValueError(
                        f"Expected status {expected_status}, got {generated.status}: "
                        f"{generated.explanation}"
                    )
            elif generated.status != "query":
                raise ValueError(generated.explanation)
            else:
                generation_success = True
                generated_cypher = execution.cypher or generated.cypher
                if execution.error is not None:
                    raise execution.error
                execution_success = True
                correct = _equal_rows(
                    execution.rows or [],
                    case["expectedRows"],
                    case.get("numericTolerance", 1e-9),
                    case.get("ordered", False),
                )
        except (ValueError, RuntimeError) as exc:
            error = str(exc)

        results.append(
            EvaluationCaseResult(
                id=case["id"],
                question=case["question"],
                generation_success=generation_success,
                execution_success=execution_success,
                correct=correct,
                duration_ms=round((perf_counter() - started_at) * 1000),
                generated_cypher=generated_cypher,
                error=error,
                attempts=attempts,
            )
        )
    return results
