from __future__ import annotations

import difflib
import logging
import unicodedata
from functools import lru_cache
from typing import Any

from neo4j import Driver, GraphDatabase, READ_ACCESS, Result
from neo4j.exceptions import Neo4jError

from app.config import Settings
from app.cypher import (
    correct_relationship_directions,
    find_datetime_type_mismatches,
    find_label_property_mismatches,
    find_relationship_direction_mismatches,
    find_value_filters,
    replace_filter_value,
)

logger = logging.getLogger(__name__)

# GQL warnings for an unknown label, relationship type, and property key.
_UNKNOWN_SCHEMA_STATUSES = {"01N50", "01N51", "01N52"}
_MAX_SUGGESTION_SCAN = 5000
_MAX_LISTED_VALUES = 30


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


def _raise_for_unknown_schema(
    explain_result: Result, relationships: set[tuple[str, str, str]]
) -> None:
    # Unknown labels, relationship types, and property keys only produce
    # warnings, so such a query would otherwise run and silently return nothing.
    unknown = [
        status.status_description
        for status in explain_result.consume().gql_status_objects
        if status.gql_status in _UNKNOWN_SCHEMA_STATUSES
    ]
    if unknown:
        raise DatabaseQueryError(
            "The query references schema that does not exist: "
            + " ".join(unknown)
            + " The only relationships are "
            + ", ".join(
                f"(:{start})-[:{rel_type}]->(:{end})"
                for start, rel_type, end in sorted(relationships)
            )
            + ".",
            category="unknown_schema",
        )


@lru_cache(maxsize=1)
def _get_driver(uri: str, username: str, password: str) -> Driver:
    return GraphDatabase.driver(uri, auth=(username, password), connection_timeout=5)


@lru_cache(maxsize=1)
def _label_properties(
    uri: str, username: str, password: str, database: str
) -> dict[str, dict[str, list[str]]]:
    label_properties: dict[str, dict[str, list[str]]] = {}
    with _get_driver(uri, username, password).session(
        database=database, default_access_mode=READ_ACCESS
    ) as session:
        records = session.run(
            "CALL db.schema.nodeTypeProperties() "
            "YIELD nodeLabels, propertyName, propertyTypes "
            "RETURN nodeLabels, propertyName, propertyTypes"
        )
        for record in records:
            for label in record["nodeLabels"]:
                properties = label_properties.setdefault(label, {})
                if record["propertyName"] is not None:
                    properties[record["propertyName"]] = record["propertyTypes"] or []
        # Relationship types share this map so property reads on them are checked too.
        records = session.run(
            "CALL db.schema.relTypeProperties() YIELD relType, propertyName, propertyTypes "
            "RETURN relType, propertyName, propertyTypes"
        )
        for record in records:
            properties = label_properties.setdefault(record["relType"].strip(":`"), {})
            if record["propertyName"] is not None:
                properties[record["propertyName"]] = record["propertyTypes"] or []
    return label_properties


@lru_cache(maxsize=1)
def _relationships(
    uri: str, username: str, password: str, database: str
) -> set[tuple[str, str, str]]:
    with _get_driver(uri, username, password).session(
        database=database, default_access_mode=READ_ACCESS
    ) as session:
        # labels() is empty for these virtual nodes on Neo4j 5, so the endpoints are
        # read from the returned nodes instead.
        record = session.run(
            "CALL db.schema.visualization() YIELD nodes, relationships "
            "RETURN nodes, relationships"
        ).single(strict=True)
        return {
            (start, relationship.type, end)
            for relationship in record["relationships"]
            for start in relationship.start_node.labels
            for end in relationship.end_node.labels
        }


def correct_directions(query: str, settings: Settings) -> str:
    """Reverse arrows in a query that the graph only has the other way round.

    Parameters
    ----------
    query : str
        A validated read query.
    settings : Settings
        Database connection settings.

    Returns
    -------
    str
        The corrected query, or the same query if nothing needed correcting.
    """
    if "[" not in query or not settings.neo4j_password:
        return query
    try:
        relationships = _relationships(
            settings.neo4j_uri,
            settings.neo4j_username,
            settings.neo4j_password,
            settings.neo4j_database,
        )
    except Neo4jError as exc:
        raise DatabaseQueryError(f"Neo4j rejected the query: {exc.message}") from exc
    return correct_relationship_directions(query, relationships)


def _normalize(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value))
    text = "".join(char for char in text if not unicodedata.combining(char))
    return text.casefold().replace("_", " ").replace("-", " ").strip()


def resolve_filter_values(
    query: str, parameters: dict[str, Any], settings: Settings
) -> tuple[str, dict[str, Any], list[str]]:
    """Match filter values to the way the graph stores them.

    A value that differs from exactly one stored value only in case, accents, or
    separators is replaced with it. Any other value no node has is reported.

    Parameters
    ----------
    query : str
        A validated read query.
    parameters : dict[str, Any]
        The query's parameters.
    settings : Settings
        Database connection settings.

    Returns
    -------
    tuple[str, dict[str, Any], list[str]]
        The query and parameters to run, and one warning per unmatched value with
        similar stored values if there are any.
    """
    filters = find_value_filters(query, parameters)
    if not filters or not settings.neo4j_password:
        return query, parameters, []

    driver = _get_driver(
        settings.neo4j_uri, settings.neo4j_username, settings.neo4j_password
    )
    warnings: list[str] = []
    try:
        with driver.session(
            database=settings.neo4j_database, default_access_mode=READ_ACCESS
        ) as session:
            for label, prop, value in filters:
                if session.run(
                    f"MATCH (n:{label} {{{prop}: $value}}) RETURN 1 LIMIT 1", value=value
                ).single():
                    continue
                stored = session.run(
                    f"MATCH (n:{label}) WHERE n.{prop} IS NOT NULL "
                    f"RETURN DISTINCT n.{prop} AS value LIMIT {_MAX_SUGGESTION_SCAN}"
                ).value()
                same = [item for item in stored if _normalize(item) == _normalize(value)]
                used_elsewhere = any(
                    other == value and other_prop != prop
                    for _, other_prop, other in filters
                )
                if (
                    isinstance(value, str)
                    and len(same) == 1
                    and isinstance(same[0], str)
                    and not used_elsewhere
                ):
                    query = replace_filter_value(query, value, same[0])
                    parameters = {
                        name: same[0] if item == value else item
                        for name, item in parameters.items()
                    }
                    continue
                by_text = {_normalize(item): item for item in stored}
                similar = [
                    by_text[text]
                    for text in difflib.get_close_matches(_normalize(value), by_text)
                ]
                if not similar and len(stored) <= _MAX_LISTED_VALUES:
                    similar = stored
                hint = (
                    f" Stored values include {', '.join(map(repr, similar))}."
                    if similar
                    else ""
                )
                warnings.append(f"No {label} has {prop} = {value!r}.{hint}")
    except Neo4jError as exc:
        raise DatabaseQueryError(f"Neo4j rejected the query: {exc.message}") from exc
    return query, parameters, warnings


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
        label_properties = _label_properties(
            settings.neo4j_uri,
            settings.neo4j_username,
            settings.neo4j_password,
            settings.neo4j_database,
        )
        mismatches = find_label_property_mismatches(query, label_properties)
        if mismatches:
            raise DatabaseQueryError(
                "The query reads properties from the wrong node label: "
                + " ".join(mismatches),
                category="wrong_label_property",
            )
        wrong_types = find_datetime_type_mismatches(
            query,
            parameters,
            {
                (label, prop)
                for label, properties in label_properties.items()
                for prop, types in properties.items()
                if any(
                    # Neo4j 5 reports "DateTime"; later versions "ZONED DATETIME".
                    name == "DateTime" or name.startswith("ZONED DATETIME")
                    for name in types
                )
            },
        )
        if wrong_types:
            raise DatabaseQueryError(
                "The query compares values of different types: " + " ".join(wrong_types),
                category="wrong_type",
            )
        relationships = _relationships(
            settings.neo4j_uri,
            settings.neo4j_username,
            settings.neo4j_password,
            settings.neo4j_database,
        )
        wrong_directions = find_relationship_direction_mismatches(query, relationships)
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
                _raise_for_unknown_schema(
                    transaction.run("EXPLAIN " + query, parameters), relationships
                )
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
