"""Score the app on the benchmark halves and the fresh questions."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app import evaluation  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.models import EvaluationCaseResult  # noqa: E402

FRESH_PATH = PROJECT_ROOT / "olist_fresh_questions.json"


def _report(name: str, results: list[EvaluationCaseResult]) -> None:
    correct = sum(result.correct for result in results)
    print(f"{name}: {correct}/{len(results)}", flush=True)


def main() -> None:
    settings = get_settings()
    print(f"Model: {settings.ollama_model}", flush=True)

    evaluation.BENCHMARK_PATH = FRESH_PATH
    _report("Fresh questions", evaluation.evaluate_benchmarks(200, settings))

    evaluation.BENCHMARK_PATH = PROJECT_ROOT / "olist_benchmarks.json"
    results = sorted(
        evaluation.evaluate_benchmarks(200, settings),
        key=lambda result: hashlib.sha256(result.id.encode()).hexdigest(),
    )
    half = len(results) // 2
    # Misses are not listed for the check half, which must stay unread to be useful.
    _report("Tuning half", results[:half])
    _report("Check half", results[half:])
    _report("Benchmark total", results)


if __name__ == "__main__":
    main()
