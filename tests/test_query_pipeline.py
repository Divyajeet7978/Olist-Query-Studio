from app.config import Settings
from app.models import GeneratedCypher
from app.neo4j_client import DatabaseQueryError
from app.query_pipeline import generate_and_run


def _generated(cypher: str) -> GeneratedCypher:
    return GeneratedCypher(
        status="query",
        cypher=cypher,
        explanation="test query",
    )


def test_retries_a_rejected_query_once_with_execution_error(monkeypatch) -> None:
    import app.query_pipeline as pipeline

    responses = iter(
        [
            _generated("MATCH (n) RETURN n"),
            _generated("MATCH (n) RETURN count(n) AS count"),
        ]
    )
    generation_repairs = []

    def fake_generate(question, settings, repair=None):
        generation_repairs.append(repair)
        return next(responses)

    executions = iter(
        [
            DatabaseQueryError("syntax error"),
            ([{"count": 1}], False),
        ]
    )

    def fake_run(query, parameters, settings):
        result = next(executions)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(pipeline, "generate_cypher", fake_generate)
    monkeypatch.setattr(pipeline, "run_read_query", fake_run)

    result = generate_and_run("How many nodes?", Settings())

    assert result.error is None
    assert result.rows == [{"count": 1}]
    assert result.cypher == "MATCH (n) RETURN count(n) AS count"
    assert len(generation_repairs) == 2
    assert generation_repairs[0] is None
    assert generation_repairs[1][1] == "syntax error"


def test_does_not_retry_more_than_once(monkeypatch) -> None:
    import app.query_pipeline as pipeline

    generation_repairs = []

    def fake_generate(question, settings, repair=None):
        generation_repairs.append(repair)
        return _generated("MATCH (n) RETURN n")

    def fake_run(query, parameters, settings):
        raise DatabaseQueryError("still invalid")

    monkeypatch.setattr(pipeline, "generate_cypher", fake_generate)
    monkeypatch.setattr(pipeline, "run_read_query", fake_run)

    result = generate_and_run("Show nodes", Settings())

    assert isinstance(result.error, DatabaseQueryError)
    assert len(generation_repairs) == 2


def test_clarification_is_not_counted_as_prepared(monkeypatch) -> None:
    import app.evaluation as evaluation
    from app.query_pipeline import QueryExecution

    clarification = GeneratedCypher(
        status="clarification", cypher="", explanation="Which year?"
    )
    monkeypatch.setattr(
        evaluation,
        "generate_and_run",
        lambda question, settings: QueryExecution(generated=clarification),
    )

    [result] = evaluation.evaluate_benchmarks(1, Settings())

    assert not result.generation_success
    assert result.error == "Which year?"
