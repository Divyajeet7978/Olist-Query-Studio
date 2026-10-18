from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any

from neo4j import Driver, GraphDatabase, READ_ACCESS, Result
from neo4j.exceptions import Neo4jError

from app.config import Settings
from app.cypher import (
    find_label_property_mismatches,
    find_relationship_direction_mismatches,
)

logger = logging.getLogger(__name__)

# GQL warnings for an unknown label, relationship type, and property key.
_UNKNOWN_SCHEMA_STATUSES = {"01N50", "01N51", "01N52"}


class DatabaseQueryError(RuntimeError):
    def __init__(self, message: str, category: str = "database") -> None:
        super().__init__(message)
        self.category = category


def _serialize(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "iso_format"):
        return value.iso_format()
    if isinstance(value, dict):
        return {str(key): _serialize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serialize(item) for item in value]
    return str(value)


def _raise_for_unknown_schema(explain_result: Result) -> None:
    # Unknown labels, relationship types, and property keys only produce
    # warnings, so such a query would otherwise run and silently return nothing.
    unknown = [
        status.status_description
        for status in explain_result.consume().gql_status_objects
        if status.gql_status in _UNKNOWN_SCHEMA_STATUSES
    ]
    if unknown:
        raise DatabaseQueryError(
            "The query references schema that does not exist: " + " ".join(unknown),
            category="unknown_schema",
        )


@lru_cache(maxsize=1)
def _get_driver(uri: str, username: str, password: str) -> Driver:
    return GraphDatabase.driver(uri, auth=(username, password), connection_timeout=5)


@lru_cache(maxsize=1)
def _label_properties(
    uri: str, username: str, password: str, database: str
) -> dict[str, set[str]]:
    label_properties: dict[str, set[str]] = {}
    with _get_driver(uri, username, password).session(
        database=database, default_access_mode=READ_ACCESS
    ) as session:
        records = session.run(
            "CALL db.schema.nodeTypeProperties() YIELD nodeLabels, propertyName "
            "RETURN nodeLabels, propertyName"
        )
        for record in records:
            for label in record["nodeLabels"]:
                properties = label_properties.setdefault(label, set())
                if record["propertyName"] is not None:
                    properties.add(record["propertyName"])
    return label_properties


@lru_cache(maxsize=1)
def _relationships(
    uri: str, username: str, password: str, database: str
) -> set[tuple[str, str, str]]:
    with _get_driver(uri, username, password).session(
        database=database, default_access_mode=READ_ACCESS
    ) as session:
        records = session.run(
            "CALL db.schema.visualization() YIELD relationships "
            "UNWIND relationships AS relationship "
            "RETURN labels(startNode(relationship)) AS start, "
            "type(relationship) AS type, labels(endNode(relationship)) AS end"
        )
        return {
            (start, record["type"], end)
            for record in records
            for start in record["start"]
            for end in record["end"]
        }


def run_read_query(
    query: str,
    parameters: dict[str, Any],
    settings: Settings,
) -> tuple[list[dict[str, Any]], bool]:
    if not settings.neo4j_password:
        raise DatabaseQueryError(
            "NEO4J_PASSWORD is not configured. Run scripts/setup_readonly_user.py first.",
            category="configuration",
        )

    driver = _get_driver(
        settings.neo4j_uri, settings.neo4j_username, settings.neo4j_password
    )
    try:
        mismatches = find_label_property_mismatches(
            query,
            _label_properties(
                settings.neo4j_uri,
                settings.neo4j_username,
                settings.neo4j_password,
                settings.neo4j_database,
            ),
        )
        if mismatches:
            raise DatabaseQueryError(
                "The query reads properties from the wrong node label: "
                + " ".join(mismatches),
                category="wrong_label_property",
            )
        wrong_directions = find_relationship_direction_mismatches(
            query,
            _relationships(
                settings.neo4j_uri,
                settings.neo4j_username,
                settings.neo4j_password,
                settings.neo4j_database,
            ),
        )
        if wrong_directions:
            raise DatabaseQueryError(
                "The query follows relationships the graph does not have: "
                + " ".join(wrong_directions),
                category="wrong_direction",
            )
        with driver.session(
            database=settings.neo4j_database,
            default_access_mode=READ_ACCESS,
        ) as session:
            with session.begin_transaction(
                timeout=settings.query_timeout_seconds
            ) as transaction:
                _raise_for_unknown_schema(transaction.run("EXPLAIN " + query, parameters))
                result = transaction.run(query, parameters)
                rows: list[dict[str, Any]] = []
                truncated = False
                for record in result:
                    if len(rows) >= settings.max_result_rows:
                        truncated = True
                        break
                    rows.append(
                        {key: _serialize(value) for key, value in record.items()}
                    )
                if truncated:
                    transaction.rollback()
                else:
                    transaction.commit()
                return rows, truncated
    except Neo4jError as exc:
        logger.exception("Neo4j rejected or could not execute a read query")
        raise DatabaseQueryError(f"Neo4j rejected the query: {exc.message}") from exc
