import pytest

from app.cypher import (
    CypherValidationError,
    find_label_property_mismatches,
    find_relationship_direction_mismatches,
    validate_read_query,
)


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (o:Order) RETURN count(o) AS orders",
        "OPTIONAL MATCH (o:Order) RETURN o.status",
        "MATCH (o:Order) WHERE o.status = 'create' RETURN o.orderId",
    ],
)
def test_accepts_read_queries(query: str) -> None:
    assert validate_read_query(query) == query


@pytest.mark.parametrize(
    "query",
    [
        "CREATE (:Order)",
        "MATCH (o:Order) DELETE o",
        "MATCH (o:Order) SET o.status = 'x' RETURN o",
        "CALL dbms.shutdown()",
        "LOAD CSV FROM 'file:///secrets.csv' AS row RETURN row",
        "MATCH (o:Order) RETURN o; CREATE (:Order)",
        "MATCH (o:Order) // comment\nRETURN o",
        "WITH 1 AS value RETURN value",
    ],
)
def test_rejects_mutations_procedures_and_non_match_queries(query: str) -> None:
    with pytest.raises(CypherValidationError):
        validate_read_query(query)


def test_dangerous_words_inside_string_literals_are_not_treated_as_clauses() -> None:
    query = "MATCH (o:Order) WHERE o.status = 'delete' RETURN o.orderId"
    assert validate_read_query(query) == query


def test_rejects_oversized_query() -> None:
    with pytest.raises(CypherValidationError, match="10,000 characters"):
        validate_read_query("MATCH (n) RETURN n " + "x" * 10_000)


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (o:Order) WITH datetime($from) AS start RETURN start",
        "MATCH (o:Order) WHERE o.status <> 'http://x;y' RETURN count(o) AS orders",
    ],
)
def test_accepts_admin_words_as_aliases_and_markers_inside_strings(query: str) -> None:
    assert validate_read_query(query) == query


def test_rejects_comment_that_starts_outside_a_string_literal() -> None:
    with pytest.raises(CypherValidationError):
        validate_read_query("MATCH (n) /* 'x */ CREATE (m) RETURN m '")


LABEL_PROPERTIES = {
    "Order": {"status", "purchaseAt", "deliveredAt"},
    "Product": {"productId", "categoryName"},
    "Category": {"categoryName", "nameEnglish"},
}


def test_reports_property_read_from_the_wrong_label() -> None:
    query = (
        "MATCH (o:Order)-[:HAS_ITEM]->(i:OrderItem)-[:OF_PRODUCT]->(p:Product) "
        "RETURN p.nameEnglish AS productName, avg(o.purchaseAt) AS a"
    )

    [problem] = find_label_property_mismatches(query, LABEL_PROPERTIES)

    assert "Product has no property nameEnglish" in problem
    assert "Category" in problem


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (p:Product)-[:IN_CATEGORY]->(c:Category) RETURN c.nameEnglish AS name",
        "MATCH (o:Order) RETURN duration.inSeconds(o.purchaseAt, o.deliveredAt).seconds / 86400.0 AS d",
        "MATCH (x:Product) RETURN x.productId AS id UNION MATCH (x:Category) RETURN x.nameEnglish AS id",
        "MATCH (o:Order) WHERE o.status = 'p.nameEnglish' RETURN count(o) AS orders",
    ],
)
def test_ignores_valid_properties_functions_rebound_variables_and_strings(query: str) -> None:
    assert find_label_property_mismatches(query, LABEL_PROPERTIES) == []


RELATIONSHIPS = {
    ("Customer", "PLACED", "Order"),
    ("Order", "HAS_ITEM", "OrderItem"),
    ("OrderItem", "SOLD_BY", "Seller"),
}


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (o:Order {status: 'delivered'})-[:PLACED]->(c:Customer) RETURN count(o) AS n",
        "MATCH (c:Customer)<-[:PLACED]-(o:Order) RETURN count(o) AS n",
        "MATCH (c:Customer) MATCH (o:Order)-[:PLACED]->(c) RETURN count(o) AS n",
        "MATCH (:Seller)<-[:HAS_ITEM]-(i:OrderItem) RETURN count(i) AS n",
    ],
)
def test_reports_relationships_written_in_the_wrong_direction(query: str) -> None:
    problems = find_relationship_direction_mismatches(query, RELATIONSHIPS)

    assert len(problems) == 1
    assert "goes from" in problems[0] or "does not connect" in problems[0]


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (c:Customer)-[:PLACED]->(o:Order {status: 'delivered'})-[:HAS_ITEM]->(i:OrderItem)-[:SOLD_BY]->(s:Seller) RETURN count(i) AS n",
        "MATCH (o:Order)<-[:PLACED]-(c:Customer) RETURN count(o) AS n",
        "MATCH (o:Order)-[:PLACED]-(c:Customer) RETURN count(o) AS n",
        "MATCH (x)-[:PLACED]->(o:Order) RETURN count(o) AS n",
        "MATCH (c:Customer)-[p:PLACED]->(o) WHERE c.state = '(a:Order)-[:PLACED]->(b:Customer)' RETURN count(o) AS n",
        "MATCH (o:Order) WHERE NOT (o)-[:HAS_ITEM]->(:OrderItem) RETURN count(o) AS n",
    ],
)
def test_accepts_correct_undirected_unlabelled_and_quoted_patterns(query: str) -> None:
    assert find_relationship_direction_mismatches(query, RELATIONSHIPS) == []
