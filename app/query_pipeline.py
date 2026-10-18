from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.config import Settings
from app.cypher import CypherValidationError, validate_read_query
from app.models import GeneratedCypher, QueryAttempt
from app.neo4j_client import DatabaseQueryError, run_read_query
from app.ollama_client import generate_cypher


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
            cypher = validate_read_query(generated.cypher)
            rows, truncated = run_read_query(cypher, generated.parameters, settings)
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

        warnings = _empty_column_warnings(rows)
        attempts.append(
            QueryAttempt(
                cypher=cypher,
                validation_passed=True,
                error_category="empty_column" if warnings else None,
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
                + " If null is the correct answer, return the same query.",
            ),
        )

    raise RuntimeError("Query correction attempts ended unexpectedly.")
