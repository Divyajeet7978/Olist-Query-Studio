from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.config import Settings
from app.cypher import (
    CypherValidationError,
    find_mislabelled_averages,
    finish_with_return,
    use_temporal_accessors,
    validate_read_query,
)
from app.models import GeneratedCypher, QueryAttempt
from app.neo4j_client import (
    DatabaseQueryError,
    correct_directions,
    resolve_filter_values,
    run_read_query,
)
from app.ollama_client import generate_cypher

_SINGLE_COUNT_QUESTION = re.compile(r"\s*how many\b", re.IGNORECASE)
_GROUPING_WORD = re.compile(r"\b(?:each|every|per|by|and|which|list)\b", re.IGNORECASE)


@dataclass(frozen=True)
class QueryExecution:
    generated: GeneratedCypher
    cypher: str | None = None
    rows: list[dict[str, Any]] | None = None
    truncated: bool = False
    error: CypherValidationError | DatabaseQueryError | None = None
    warnings: list[str] = field(default_factory=list)
    attempts: list[QueryAttempt] = field(default_factory=list)


def _empty_column_warnings(rows: list[dict[str, Any]]) -> list[str]:
    if not rows:
        return []
    return [
        f"Column {column} is null in every row; the query may read a property "
        "that this node does not have."
        for column in rows[0]
        if all(row.get(column) is None for row in rows)
    ]


def _count_warnings(question: str, rows: list[dict[str, Any]]) -> list[str]:
    if (
        len(rows) < 2
        or not _SINGLE_COUNT_QUESTION.match(question)
        or _GROUPING_WORD.search(question)
    ):
        return []
    return [
        f"The question asks for one number but the query returned {len(rows)} rows; "
        "return a single count(...) of them with no other column and no LIMIT."
    ]


def generate_and_run(
    question: str, settings: Settings, max_attempts: int = 2
) -> QueryExecution:
    generated = generate_cypher(question, settings)
    fallback: QueryExecution | None = None
    attempts: list[QueryAttempt] = []
    for attempt in range(max_attempts):
        last_attempt = attempt == max_attempts - 1
        if generated.status != "query":
            return fallback or QueryExecution(generated=generated, attempts=attempts)

        cypher: str | None = None
        try:
            cypher = validate_read_query(
                use_temporal_accessors(finish_with_return(generated.cypher))
            )
            cypher = correct_directions(cypher, settings)
            cypher, parameters, unmatched = resolve_filter_values(
                cypher, generated.parameters, settings
            )
            generated = generated.model_copy(update={"parameters": parameters})
            rows, truncated = run_read_query(cypher, parameters, settings)
        except (CypherValidationError, DatabaseQueryError) as exc:
            attempts.append(
                QueryAttempt(
                    cypher=generated.cypher,
                    validation_passed=cypher is not None,
                    error_category=getattr(exc, "category", "validation"),
                )
            )
            if last_attempt:
                return fallback or QueryExecution(
                    generated=generated,
                    cypher=cypher or generated.cypher,
                    error=exc,
                    attempts=attempts,
                )
            generated = generate_cypher(
                question,
                settings,
                repair=(generated, str(exc)),
            )
            continue

        empty_columns = _empty_column_warnings(rows)
        not_a_count = _count_warnings(question, rows)
        mislabelled = find_mislabelled_averages(cypher)
        warnings = unmatched + empty_columns + not_a_count + mislabelled
        attempts.append(
            QueryAttempt(
                cypher=cypher,
                validation_passed=True,
                error_category=next(
                    (
                        category
                        for category, found in (
                            ("unmatched_value", unmatched),
                            ("empty_column", empty_columns),
                            ("not_a_count", not_a_count),
                            ("mislabelled_average", mislabelled),
                        )
                        if found
                    ),
                    None,
                ),
            )
        )
        execution = QueryExecution(
            generated=generated,
            cypher=cypher,
            rows=rows,
            truncated=truncated,
            warnings=warnings,
            attempts=attempts,
        )
        if not warnings or last_attempt:
            return execution
        fallback = execution
        generated = generate_cypher(
            question,
            settings,
            repair=(
                generated,
                " ".join(warnings)
                + " If this result is the correct answer, return the same query.",
            ),
        )

    raise RuntimeError("Query correction attempts ended unexpectedly.")
