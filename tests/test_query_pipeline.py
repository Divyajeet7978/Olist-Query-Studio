import pytest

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
        lambda question, settings, max_attempts=2: QueryExecution(generated=clarification),
    )

    [result] = evaluation.evaluate_benchmarks(1, Settings())

    assert not result.generation_success
    assert result.error == "Which year?"


def _patch(monkeypatch, generated, results):
    import app.query_pipeline as pipeline

    generated, results = iter(generated), iter(results)
    repairs = []

    def fake_generate(question, settings, repair=None):
        repairs.append(repair)
        return next(generated)

    def fake_run(query, parameters, settings):
        result = next(results)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(pipeline, "generate_cypher", fake_generate)
    monkeypatch.setattr(pipeline, "run_read_query", fake_run)
    return repairs


def test_all_null_column_triggers_one_repair(monkeypatch) -> None:
    repairs = _patch(
        monkeypatch,
        [_generated("MATCH (n) RETURN 1 AS a"), _generated("MATCH (n) RETURN 2 AS a")],
        [([{"name": None, "days": 12.5}], False), ([{"name": "auto", "days": 35.5}], False)],
    )

    result = generate_and_run("Slowest product?", Settings())

    assert result.rows == [{"name": "auto", "days": 35.5}]
    assert result.warnings == []
    assert "name" in repairs[1][1]


def test_keeps_warning_when_repaired_column_is_still_null(monkeypatch) -> None:
    _patch(
        monkeypatch,
        [_generated("MATCH (n) RETURN 1 AS a"), _generated("MATCH (n) RETURN 2 AS a")],
        [([{"answeredAt": None}], False), ([{"answeredAt": None}], False)],
    )

    result = generate_and_run("Latest answer?", Settings())

    assert result.error is None
    assert result.rows == [{"answeredAt": None}]
    assert "answeredAt" in result.warnings[0]


def test_falls_back_to_first_rows_when_repair_fails(monkeypatch) -> None:
    _patch(
        monkeypatch,
        [_generated("MATCH (n) RETURN 1 AS a"), _generated("MATCH (n) RETURN 2 AS a")],
        [([{"name": None, "days": 12.5}], False), DatabaseQueryError("broken")],
    )

    result = generate_and_run("Slowest product?", Settings())

    assert result.error is None
    assert result.cypher == "MATCH (n) RETURN 1 AS a"
    assert result.rows == [{"name": None, "days": 12.5}]
    assert "name" in result.warnings[0]


@pytest.mark.parametrize("status", ["unsupported", "unsafe", "clarification"])
def test_declined_requests_are_not_run(monkeypatch, status: str) -> None:
    declined = GeneratedCypher(status=status, cypher="", explanation="No.")
    _patch(monkeypatch, [declined], [])

    result = generate_and_run("Delete all canceled orders.", Settings())

    assert result.generated.status == status
    assert result.rows is None and result.cypher is None


def _evaluate_one(monkeypatch, case, status):
    import app.evaluation as evaluation
    from app.query_pipeline import QueryExecution

    monkeypatch.setattr(evaluation, "_load_cases", lambda limit: [case])
    monkeypatch.setattr(
        evaluation,
        "generate_and_run",
        lambda question, settings, max_attempts=2: QueryExecution(
            generated=GeneratedCypher(status=status, cypher="", explanation="No.")
        ),
    )
    [result] = evaluation.evaluate_benchmarks(1, Settings())
    return result


def test_refusal_case_passes_when_the_expected_status_is_returned(monkeypatch) -> None:
    case = {"id": "delete", "question": "Delete all canceled orders.", "expectedStatus": "unsafe"}

    result = _evaluate_one(monkeypatch, case, "unsafe")

    assert result.correct and result.error is None


def test_refusal_case_fails_on_a_different_status(monkeypatch) -> None:
    case = {"id": "delete", "question": "Delete all canceled orders.", "expectedStatus": "unsafe"}

    result = _evaluate_one(monkeypatch, case, "unsupported")

    assert not result.correct
    assert "unsafe" in result.error


def test_records_each_attempt_with_a_sanitized_error_category(monkeypatch) -> None:
    from app.models import QueryAttempt

    _patch(
        monkeypatch,
        [_generated("CREATE (n)"), _generated("MATCH (n) RETURN n"), _generated("MATCH (n) RETURN 1 AS a")],
        [DatabaseQueryError("secret detail", category="unknown_schema")],
    )

    result = generate_and_run("Count nodes", Settings())

    assert result.attempts == [
        QueryAttempt(cypher="CREATE (n)", validation_passed=False, error_category="validation"),
        QueryAttempt(cypher="MATCH (n) RETURN n", validation_passed=True, error_category="unknown_schema"),
    ]
    assert "secret" not in str(result.attempts)


def test_records_empty_column_and_success_attempts(monkeypatch) -> None:
    from app.models import QueryAttempt

    _patch(
        monkeypatch,
        [_generated("MATCH (n) RETURN 1 AS a"), _generated("MATCH (n) RETURN 2 AS a")],
        [([{"name": None}], False), ([{"name": "x"}], False)],
    )

    result = generate_and_run("Name?", Settings())

    assert [attempt.error_category for attempt in result.attempts] == ["empty_column", None]


def test_single_attempt_mode_does_not_ask_for_a_correction(monkeypatch) -> None:
    repairs = _patch(
        monkeypatch,
        [_generated("MATCH (n) RETURN n")],
        [DatabaseQueryError("broken")],
    )

    result = generate_and_run("Show nodes", Settings(), max_attempts=1)

    assert isinstance(result.error, DatabaseQueryError)
    assert repairs == [None]
    assert len(result.attempts) == 1


def test_evaluation_reports_corrected_and_recovered_cases(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    import app.main as main
    from app.models import EvaluationCaseResult, QueryAttempt

    first = QueryAttempt(cypher="a", validation_passed=True, error_category="database")
    second = QueryAttempt(cypher="b", validation_passed=True, error_category=None)

    def case(correct, attempts):
        return EvaluationCaseResult(
            id="x", question="q", generation_success=True, execution_success=correct,
            correct=correct, attempts=attempts,
        )

    received = {}

    def fake_evaluate(limit, settings, max_attempts):
        received["max_attempts"] = max_attempts
        return [case(True, [first, second]), case(False, [first, first]), case(True, [second])]

    monkeypatch.setattr(main, "evaluate_benchmarks", fake_evaluate)

    body = TestClient(main.app).post("/api/evaluate", json={"limit": 3, "max_attempts": 1}).json()

    assert received["max_attempts"] == 1
    assert body["corrected"] == 2
    assert body["recovered"] == 1


def test_unmatched_filter_value_triggers_one_repair(monkeypatch) -> None:
    import app.query_pipeline as pipeline

    repairs = _patch(
        monkeypatch,
        [_generated("MATCH (n) RETURN 1 AS a"), _generated("MATCH (n) RETURN 2 AS a")],
        [([{"orders": 0}], False), ([{"orders": 625}], False)],
    )
    warnings = iter([["No Order has status = 'cancelled'."], []])
    monkeypatch.setattr(
        pipeline,
        "resolve_filter_values",
        lambda query, parameters, settings: (query, parameters, next(warnings)),
    )

    result = generate_and_run("How many cancelled orders?", Settings())

    assert result.rows == [{"orders": 625}]
    assert result.warnings == []
    assert "cancelled" in repairs[1][1]
    assert [a.error_category for a in result.attempts] == ["unmatched_value", None]


@pytest.mark.parametrize(
    ("question", "corrected"),
    [
        ("How many sellers sold 100 items?", True),
        ("How many orders are there in each status?", False),
        ("Which sellers sold 100 items?", False),
    ],
)
def test_list_for_a_single_count_question_triggers_one_repair(
    monkeypatch, question: str, corrected: bool
) -> None:
    listed = [{"seller": "a"}, {"seller": "b"}]
    _patch(
        monkeypatch,
        [_generated("MATCH (n) RETURN 1 AS a"), _generated("MATCH (n) RETURN 2 AS a")],
        [(listed, False), ([{"sellers": 2}], False)],
    )

    result = generate_and_run(question, Settings())

    assert result.rows == ([{"sellers": 2}] if corrected else listed)


def test_repair_prompt_does_not_replay_the_failed_query_as_an_answer(monkeypatch) -> None:
    import app.ollama_client as client

    sent = {}
    monkeypatch.setattr(
        client, "chat_structured", lambda messages, model, settings: sent.update(m=messages)
    )

    client.generate_cypher("How many?", Settings(), repair=(_generated("MATCH (n) BAD"), "boom"))

    assert [message["role"] for message in sent["m"]] == ["system", "user"]
    assert all(text in sent["m"][1]["content"] for text in ("How many?", "MATCH (n) BAD", "boom"))


def test_sum_named_as_an_average_triggers_one_repair(monkeypatch) -> None:
    repairs = _patch(
        monkeypatch,
        [
            _generated("MATCH (p:Payment) RETURN sum(p.value) AS averageValue"),
            _generated("MATCH (p:Payment) RETURN avg(p.value) AS averageValue"),
        ],
        [([{"averageValue": 900.0}], False), ([{"averageValue": 145.0}], False)],
    )

    result = generate_and_run("What is the average payment?", Settings())

    assert result.rows == [{"averageValue": 145.0}]
    assert result.warnings == []
    assert "averageValue" in repairs[1][1]
    assert [a.error_category for a in result.attempts] == ["mislabelled_average", None]
