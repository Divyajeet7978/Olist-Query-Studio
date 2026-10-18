from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.config import Settings
from app.cypher import CypherValidationError, validate_read_query
from app.models import GeneratedCypher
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


def _empty_column_warnings(rows: list[dict[str, Any]]) -> list[str]:
    if not rows:
        return []
    return [
        f"Column {column} is null in every row; the query may read a property "
        "that this node does not have."
        for column in rows[0]
        if all(row.get(column) is None for row in rows)
    ]


def generate_and_run(question: str, settings: Settings) -> QueryExecution:
    generated = generate_cypher(question, settings)
    fallback: QueryExecution | None = None
    for attempt in range(2):
        if generated.status == "clarification":
            return fallback or QueryExecution(generated=generated)

        cypher: str | None = None
        try:
            cypher = validate_read_query(generated.cypher)
            rows, truncated = run_read_query(cypher, generated.parameters, settings)
        except (CypherValidationError, DatabaseQueryError) as exc:
            if attempt == 1:
                return fallback or QueryExecution(
                    generated=generated,
                    cypher=cypher or generated.cypher,
                    error=exc,
                )
            generated = generate_cypher(
                question,
                settings,
                repair=(generated, str(exc)),
            )
            continue

        execution = QueryExecution(
            generated=generated,
            cypher=cypher,
            rows=rows,
            truncated=truncated,
            warnings=_empty_column_warnings(rows),
        )
        if not execution.warnings or attempt == 1:
            return execution
        fallback = execution
        generated = generate_cypher(
            question,
            settings,
            repair=(
                generated,
                " ".join(execution.warnings)
                + " If null is the correct answer, return the same query.",
            ),
        )

    raise RuntimeError("Query correction attempts ended unexpectedly.")
