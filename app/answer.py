from __future__ import annotations

import json
import re
from typing import Any

from app.config import Settings
from app.models import ResultSummary
from app.ollama_client import OllamaError, chat_structured

MAX_SUMMARY_ROWS = 20
# A leading minus counts unless it joins digits, as in "2018-03".
_NUMBER = re.compile(r"(?:(?<![\w.])[-\u2212])?\d[\d,]*(?:\.\d+)?")

_SYSTEM_PROMPT = """\
You answer an analytics question in plain English, using only the query result rows
provided. Write a complete sentence that restates what was asked, for example:
"The SP customer state had the most unique customers, with 40,302."
If several rows are returned, give one short sentence followed by a bulleted list
with every row.

- Name what each value really is according to the Cypher query, not the column
  alias: a column read from Category is a category even if it is called productName,
  so write "the health_beauty category", not "the product health_beauty".
- Money is in Brazilian reais; write amounts as R$ 1,234.56.
- Durations divided by 86400 are in days.
- Use the numbers exactly as given; you may round them to two decimal places.
- Do not add numbers, causes, or comparisons that are not in the rows.
"""


def _numbers(text: str) -> list[str]:
    return [
        match.rstrip(",").replace(",", "").replace("\u2212", "-")
        for match in _NUMBER.findall(text)
    ]


def numbers_are_grounded(
    sentence: str, rows: list[dict[str, Any]], question: str
) -> bool:
    numeric_values = [
        float(value)
        for row in rows
        for value in row.values()
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    ]
    text_values = " ".join(
        str(value) for row in rows for value in row.values() if isinstance(value, str)
    )
    known_tokens = set(_numbers(question + " " + text_values))

    for token in _numbers(sentence):
        if token in known_tokens:
            continue
        decimals = len(token.split(".")[1]) if "." in token else 0
        allowed_error = 0.5 * 10**-decimals + 1e-9
        if not any(abs(float(token) - value) <= allowed_error for value in numeric_values):
            return False
    return True


def describe_result(
    question: str, cypher: str, rows: list[dict[str, Any]], settings: Settings
) -> str | None:
    # Larger results are left to the table rather than summarized in part.
    if not rows or len(rows) > MAX_SUMMARY_ROWS:
        return None
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"Question: {question}\nCypher: {cypher}\n"
                f"Rows: {json.dumps(rows)}"
            ),
        },
    ]
    try:
        sentence = chat_structured(messages, ResultSummary, settings).answer.strip()
    except OllamaError:
        return None
    if not sentence or not numbers_are_grounded(sentence, rows, question):
        return None
    return sentence
