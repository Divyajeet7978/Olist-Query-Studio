import pytest

from app.cypher import CypherValidationError, validate_read_query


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
