import json

import pytest
from neo4j.exceptions import Neo4jError, ServiceUnavailable

from app.config import get_settings
from app.cypher import validate_read_query
from app.evaluation import BENCHMARK_PATH, _equal_rows
from app.neo4j_client import DatabaseQueryError, run_read_query

SETTINGS = get_settings()
CASES = [
    case
    for case in json.loads(BENCHMARK_PATH.read_text(encoding="utf-8"))["cases"]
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
