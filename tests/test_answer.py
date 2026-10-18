import pytest

import app.answer as answer
from app.config import Settings
from app.ollama_client import OllamaError

ROWS = [{"productName": "office_furniture", "averageDeliveryDays": 20.8414492086886}]
CYPHER = "MATCH (c:Category) RETURN c.nameEnglish AS productName"


@pytest.mark.parametrize(
    "sentence",
    [
        "The office_furniture category had the longest average delivery time, 20.84 days.",
        "The office_furniture category averaged about 21 days.",
        "The office_furniture category averaged 20.8414492086886 days.",
    ],
)
def test_accepts_numbers_taken_from_the_rows(sentence: str) -> None:
    assert answer.numbers_are_grounded(sentence, ROWS, "Which product is slowest?")


@pytest.mark.parametrize(
    "sentence",
    [
        "The office_furniture category averaged 20.9 days.",
        "The office_furniture category averaged 12.47 days.",
    ],
)
def test_rejects_numbers_not_in_the_rows(sentence: str) -> None:
    assert not answer.numbers_are_grounded(sentence, ROWS, "Which product is slowest?")


def test_allows_numbers_from_the_question_and_text_values() -> None:
    rows = [{"month": "2018-03", "orders": 7211}]

    assert answer.numbers_are_grounded(
        "In the top 5 months, 2018-03 had 7,211 orders.", rows, "Show the top 5 months"
    )


def test_returns_grounded_sentence(monkeypatch) -> None:
    monkeypatch.setattr(
        answer,
        "chat_structured",
        lambda messages, model, settings: model(answer="The office_furniture category averaged 20.84 days."),
    )

    assert answer.describe_result("Slowest?", CYPHER, ROWS, Settings()) == (
        "The office_furniture category averaged 20.84 days."
    )


def test_drops_sentence_with_invented_number(monkeypatch) -> None:
    monkeypatch.setattr(
        answer,
        "chat_structured",
        lambda messages, model, settings: model(answer="It averaged 30 days."),
    )

    assert answer.describe_result("Slowest?", CYPHER, ROWS, Settings()) is None


def test_returns_none_when_ollama_fails_or_there_are_no_rows(monkeypatch) -> None:
    def fail(messages, model, settings):
        raise OllamaError("down")

    monkeypatch.setattr(answer, "chat_structured", fail)

    assert answer.describe_result("Slowest?", CYPHER, ROWS, Settings()) is None
    assert answer.describe_result("Slowest?", CYPHER, [], Settings()) is None


@pytest.mark.parametrize("sentence", ["It averaged −20.84 days.", "It averaged -20.84 days."])
def test_rejects_a_sign_flip(sentence: str) -> None:
    assert not answer.numbers_are_grounded(sentence, ROWS, "Which product is slowest?")


def test_accepts_negative_values_and_hyphenated_text() -> None:
    rows = [{"month": "2018-03", "change": -4.5}]

    assert answer.numbers_are_grounded("In 2018-03 the change was -4.5.", rows, "Change by month")


def test_skips_the_summary_when_rows_would_be_left_out(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(
        answer,
        "chat_structured",
        lambda messages, model, settings: calls.append(messages) or model(answer="x"),
    )
    rows = [{"n": index} for index in range(answer.MAX_SUMMARY_ROWS + 1)]

    assert answer.describe_result("List them", CYPHER, rows, Settings()) is None
    assert calls == []
