import json

import pytest
from neo4j.exceptions import Neo4jError, ServiceUnavailable

from app.config import get_settings
from app.cypher import validate_read_query
from app.evaluation import BENCHMARK_PATH, _equal_rows
from app.neo4j_client import (
    DatabaseQueryError,
    correct_directions,
    resolve_filter_values,
    run_read_query,
)

SETTINGS = get_settings()
CASES = [
    case
    for path in (BENCHMARK_PATH, BENCHMARK_PATH.with_name("olist_fresh_questions.json"))
    for case in json.loads(path.read_text(encoding="utf-8"))["cases"]
    if "referenceCypher" in case
]


def _neo4j_available() -> bool:
    try:
        run_read_query("MATCH (o:Order) RETURN count(o) AS orders LIMIT 1", {}, SETTINGS)
    except (DatabaseQueryError, Neo4jError, ServiceUnavailable, OSError):
        return False
    return True


pytestmark = pytest.mark.skipif(
    not _neo4j_available(), reason="The local Olist Neo4j database is not reachable."
)


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_reference_cypher_still_produces_expected_rows(case: dict) -> None:
    rows, truncated = run_read_query(
        validate_read_query(case["referenceCypher"]), {}, SETTINGS
    )

    assert not truncated
    assert _equal_rows(
        rows,
        case["expectedRows"],
        case.get("numericTolerance", 1e-9),
        case.get("ordered", False),
    )


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (o:Ordr) RETURN count(o) AS orders",
        "MATCH (o:Order)-[:DELIVERED_AT]->(d) RETURN count(d) AS dates",
        "MATCH (o:Order) RETURN max(o.deliveryDate) AS latest",
    ],
)
def test_rejects_queries_that_reference_unknown_schema(query: str) -> None:
    with pytest.raises(DatabaseQueryError, match="does not exist|has no property"):
        run_read_query(query, {}, SETTINGS)


def test_rejects_property_read_from_the_wrong_label() -> None:
    query = (
        "MATCH (o:Order {status: 'delivered'})-[:HAS_ITEM]->(i:OrderItem)"
        "-[:OF_PRODUCT]->(p:Product) RETURN p.nameEnglish AS productName, "
        "count(i) AS items"
    )

    with pytest.raises(DatabaseQueryError, match="Product has no property nameEnglish"):
        run_read_query(query, {}, SETTINGS)


def test_rejects_relationship_followed_in_the_wrong_direction() -> None:
    query = (
        "MATCH (o:Order {status: 'delivered'})-[:PLACED]->(c:Customer) "
        "RETURN c.state AS state, count(o) AS orders"
    )

    with pytest.raises(DatabaseQueryError, match="PLACED goes from Customer to Order") as error:
        run_read_query(query, {}, SETTINGS)
    assert error.value.category == "wrong_direction"


@pytest.mark.parametrize(
    ("query", "suggestion"),
    [
        ("MATCH (o:Order {status: 'cancelled'}) RETURN count(o) AS n", "'canceled'"),
        ("MATCH (r:Review {score: '5'}) RETURN count(r) AS n", "5"),
    ],
)
def test_suggests_stored_values_for_an_unmatched_filter(query: str, suggestion: str) -> None:
    resolved, _, [warning] = resolve_filter_values(query, {}, SETTINGS)

    assert resolved == query
    assert suggestion in warning.split("Stored values include")[1]


def test_uses_the_stored_spelling_when_only_case_accents_or_separators_differ() -> None:
    query = (
        "MATCH (c:Customer {city: $city}), (k:Category {nameEnglish: 'Health Beauty'}) "
        "RETURN count(c) AS n"
    )

    resolved, parameters, warnings = resolve_filter_values(
        query, {"city": "São Paulo"}, SETTINGS
    )

    assert "'health_beauty'" in resolved
    assert parameters == {"city": "sao paulo"}
    assert warnings == []


def test_rejects_datetime_compared_with_a_string() -> None:
    with pytest.raises(DatabaseQueryError, match="is a datetime") as error:
        run_read_query(
            "MATCH (o:Order) WHERE o.purchaseAt >= '2017-01-01' RETURN count(o) AS n",
            {},
            SETTINGS,
        )
    assert error.value.category == "wrong_type"


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_reference_cypher_filters_use_stored_values(case: dict) -> None:
    query = case["referenceCypher"]

    assert resolve_filter_values(query, {}, SETTINGS) == (query, {}, [])


def test_corrected_direction_returns_the_reference_result() -> None:
    query = "MATCH (o:Order)-[:PLACED]->(c:Customer {state: 'SP'}) RETURN count(o) AS orders"
    case = next(case for case in CASES if case["id"] == "orders-from-sp")

    rows, _ = run_read_query(correct_directions(query, SETTINGS), {}, SETTINGS)

    assert rows == case["expectedRows"]


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_reference_cypher_directions_are_left_alone(case: dict) -> None:
    assert correct_directions(case["referenceCypher"], SETTINGS) == case["referenceCypher"]
