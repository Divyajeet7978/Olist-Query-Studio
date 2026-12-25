import pytest

from app.cypher import (
    CypherValidationError,
    correct_relationship_directions,
    find_datetime_type_mismatches,
    find_label_property_mismatches,
    find_relationship_direction_mismatches,
    find_value_filters,
    find_mislabelled_averages,
    finish_with_return,
    replace_filter_value,
    use_temporal_accessors,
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


def test_reports_wrong_property_in_an_inline_filter() -> None:
    [problem] = find_label_property_mismatches(
        "MATCH (:Order {nameEnglish: 'toys'}) RETURN count(*) AS n", LABEL_PROPERTIES
    )

    assert "Order has no property nameEnglish" in problem


def test_finds_values_in_inline_equality_in_list_and_parameter_filters() -> None:
    query = (
        "MATCH (c:Customer {state: 'SP'})-[:PLACED]->(o:Order) "
        "WHERE o.status IN ['shipped', 'it\\'s, odd'] AND c.city = $city "
        "RETURN count(o) AS n"
    )

    assert set(find_value_filters(query, {"city": "campinas"})) == {
        ("Customer", "state", "SP"),
        ("Order", "status", "shipped"),
        ("Order", "status", "it\\'s, odd"),
        ("Customer", "city", "campinas"),
    }


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (o:Order) WHERE o.status <> 'done' RETURN count(o) AS n",
        "MATCH (c:Customer) WHERE toLower(c.city) = 'sao paulo' RETURN count(c) AS n",
        "MATCH (o:Order) WITH o.status AS s WHERE s = 'done' RETURN count(s) AS n",
        "MATCH (o:Order) WHERE o.status = $missing RETURN count(o) AS n",
    ],
)
def test_ignores_filters_that_are_not_direct_equality(query: str) -> None:
    assert find_value_filters(query, {}) == []


DATETIMES = {("Order", "purchaseAt")}


@pytest.mark.parametrize(
    "condition",
    [
        "o.purchaseAt >= '2017-01-01'",
        "o.purchaseAt < date('2017-01-01')",
        "o.purchaseAt >= localdatetime('2017-01-01T00:00:00')",
        "o.purchaseAt >= $start",
    ],
)
def test_reports_datetime_compared_with_another_type(condition: str) -> None:
    query = f"MATCH (o:Order) WHERE {condition} RETURN count(o) AS n"

    [problem] = find_datetime_type_mismatches(query, {"start": "2017-01-01"}, DATETIMES)

    assert "o.purchaseAt is a datetime" in problem


@pytest.mark.parametrize(
    "condition",
    [
        "o.purchaseAt >= datetime('2017-01-01T00:00:00')",
        "o.purchaseAt >= datetime($start)",
        "o.purchaseAt.year = 2017",
        "date(o.purchaseAt) = date('2017-01-01')",
        "o.status = '2017-01-01'",
    ],
)
def test_accepts_valid_datetime_comparisons(condition: str) -> None:
    query = f"MATCH (o:Order) WHERE {condition} RETURN count(o) AS n"

    assert find_datetime_type_mismatches(query, {"start": "2017-01-01"}, DATETIMES) == []


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (
            "MATCH (c:Customer {state: 'SP'})<-[:PLACED]-(o:Order {status: 'x'}) RETURN count(o) AS n",
            "MATCH (c:Customer {state: 'SP'})-[:PLACED]->(o:Order {status: 'x'}) RETURN count(o) AS n",
        ),
        (
            "MATCH (s:Seller)-[r:SOLD_BY]->(i:OrderItem)<-[:HAS_ITEM]-(o:Order) RETURN count(i) AS n",
            "MATCH (s:Seller)<-[r:SOLD_BY]-(i:OrderItem)<-[:HAS_ITEM]-(o:Order) RETURN count(i) AS n",
        ),
        (
            "MATCH (o:Order), (c:Customer) WHERE NOT (o)-[:PLACED]->(c) RETURN count(o) AS n",
            "MATCH (o:Order), (c:Customer) WHERE NOT (o)<-[:PLACED]-(c) RETURN count(o) AS n",
        ),
        (
            "MATCH (o:Order)<-[:HAS_ITEM]-(i:OrderItem)<-[:SOLD_BY]-(s:Seller) RETURN count(i) AS n",
            "MATCH (o:Order)-[:HAS_ITEM]->(i:OrderItem)-[:SOLD_BY]->(s:Seller) RETURN count(i) AS n",
        ),
    ],
)
def test_reverses_arrows_the_graph_only_has_the_other_way(query: str, expected: str) -> None:
    assert correct_relationship_directions(query, RELATIONSHIPS) == expected
    assert find_relationship_direction_mismatches(expected, RELATIONSHIPS) == []


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (c:Customer)-[:PLACED]->(o:Order) RETURN count(o) AS n",
        "MATCH (o:Order)-[:PLACED]-(c:Customer) RETURN count(o) AS n",
        "MATCH (s:Seller)-[:PLACED]->(o:Order) RETURN count(o) AS n",
        "MATCH (c:Customer) WHERE c.state = '(a:Order)-[:PLACED]->(b:Customer)' RETURN count(c) AS n",
    ],
)
def test_leaves_valid_undirected_impossible_and_quoted_patterns_alone(query: str) -> None:
    assert correct_relationship_directions(query, RELATIONSHIPS) == query


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (r:Review {answeredAt: null}) RETURN count(r) AS n",
        "MATCH (r:Review) WHERE r.answeredAt = NULL RETURN count(r) AS n",
        "MATCH (r:Review) WHERE r.answeredAt <> null RETURN count(r) AS n",
    ],
)
def test_rejects_comparison_with_null(query: str) -> None:
    with pytest.raises(CypherValidationError, match="IS NULL"):
        validate_read_query(query)


def test_accepts_is_null() -> None:
    query = "MATCH (r:Review) WHERE r.answeredAt IS NOT NULL OR r.title IS NULL RETURN count(r) AS n"
    assert validate_read_query(query) == query


def test_reports_property_read_from_a_relationship() -> None:
    [problem] = find_label_property_mismatches(
        "MATCH (:Order)-[r:HAS_ITEM]->(:OrderItem) WHERE r.status = 'x' RETURN count(r) AS n",
        LABEL_PROPERTIES | {"HAS_ITEM": set()},
    )

    assert "HAS_ITEM has no property status (it exists on Order)" in problem


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (o:Order) RETURN o.status AS s, count(o) AS n GROUP BY s",
        "MATCH (c:Customer) WITH c.city AS city, count(c) AS n HAVING n > 2 RETURN count(city) AS n",
    ],
)
def test_explains_the_cypher_form_of_group_by_and_having(query: str) -> None:
    with pytest.raises(CypherValidationError, match="Group in WITH"):
        validate_read_query(query)


def test_replaces_only_whole_matching_literals() -> None:
    query = "MATCH (c:Customer {city: \"Santa\"}) WHERE c.state <> 'Santa Rosa' RETURN 1 AS n"

    assert replace_filter_value(query, "Santa", "d'oeste") == (
        "MATCH (c:Customer {city: 'd\\'oeste'}) WHERE c.state <> 'Santa Rosa' RETURN 1 AS n"
    )


def test_turns_a_final_with_into_return() -> None:
    query = "MATCH (c:Customer) WITH c.city AS city, count(c) AS n ORDER BY n DESC LIMIT 5"

    assert finish_with_return(query) == query.replace("WITH", "RETURN")


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (o:Order) WITH o.status AS s RETURN s",
        "MATCH (c:Customer) WHERE c.city STARTS WITH 'sao' RETURN count(c) AS n",
        "MATCH (o:Order) WITH o.status AS s, count(o) AS n WHERE n > 2",
        "MATCH (o:Order) WHERE o.status = 'WITH' RETURN count(o) AS n",
    ],
)
def test_leaves_complete_and_unfixable_queries_alone(query: str) -> None:
    assert finish_with_return(query) == query


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("MATCH (o:Order) RETURN quarter(o.purchaseAt) AS q", "MATCH (o:Order) RETURN o.purchaseAt.quarter AS q"),
        ("MATCH (o:Order) WITH o.purchaseAt AS d RETURN YEAR( d ), month(d)", "MATCH (o:Order) WITH o.purchaseAt AS d RETURN d.year, d.month"),
        ("MATCH (r:Review {title: 'year(x)'}) RETURN r.title", "MATCH (r:Review {title: 'year(x)'}) RETURN r.title"),
        ("MATCH (o:Order) RETURN o.purchaseAt.year AS year", "MATCH (o:Order) RETURN o.purchaseAt.year AS year"),
    ],
)
def test_rewrites_date_functions_as_accessors(query: str, expected: str) -> None:
    assert use_temporal_accessors(query) == expected


def test_finds_a_sum_named_as_an_average() -> None:
    messages = find_mislabelled_averages(
        "MATCH (p:Payment) RETURN p.type AS type, round(sum(p.value) * 100) / 100 AS averageValue"
    )

    assert len(messages) == 1
    assert "averageValue" in messages[0]


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (p:Payment) RETURN avg(p.value) AS averageValue",
        "MATCH (p:Payment) RETURN sum(p.value) / count(p) AS averageValue",
        "MATCH (p:Payment) RETURN sum(p.value) / 1000 AS averageValue",
        "MATCH (p:Payment) RETURN round(sum(p.value) * 100) / 100 AS total",
        "MATCH (o:Order)-[:HAS_ITEM]->(i) WITH o, sum(i.price) AS t RETURN avg(t) AS averageOrder",
    ],
)
def test_accepts_real_averages_and_plain_sums(query: str) -> None:
    assert find_mislabelled_averages(query) == []
