from __future__ import annotations

from dataclasses import dataclass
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


def generate_and_run(question: str, settings: Settings) -> QueryExecution:
    generated = generate_cypher(question, settings)
    for attempt in range(2):
        if generated.status == "clarification":
            return QueryExecution(generated=generated)

        cypher: str | None = None
        try:
            cypher = validate_read_query(generated.cypher)
            rows, truncated = run_read_query(cypher, generated.parameters, settings)
            return QueryExecution(
                generated=generated,
                cypher=cypher,
                rows=rows,
                truncated=truncated,
            )
        except (CypherValidationError, DatabaseQueryError) as exc:
            if attempt == 1:
                return QueryExecution(
                    generated=generated,
                    cypher=cypher or generated.cypher,
                    error=exc,
                )
            generated = generate_cypher(
                question,
                settings,
                repair=(generated, str(exc)),
            )

    raise RuntimeError("Query correction attempts ended unexpectedly.")
