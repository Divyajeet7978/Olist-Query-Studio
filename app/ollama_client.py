from __future__ import annotations

import logging
from typing import TypeVar

import httpx
from pydantic import BaseModel

from app.config import Settings
from app.models import GeneratedCypher

logger = logging.getLogger(__name__)
ResponseModel = TypeVar("ResponseModel", bound=BaseModel)

OLLAMA_TIMEOUT_SECONDS = 180.0

_SCHEMA_DESCRIPTION = """\
Neo4j graph schema:
- (:Customer {customerId, uniqueCustomerId, zipCodePrefix, city, state})
- (:Order {orderId, status, purchaseAt, approvedAt, carrierAt, deliveredAt, estimatedDeliveryAt})
- (:OrderItem {itemId, itemNumber, price, freightValue, shippingLimitAt})
- (:Product {productId, categoryName, nameLength, descriptionLength, photosQty, weightGrams, lengthCm, heightCm, widthCm})
- (:Seller {sellerId, zipCodePrefix, city, state})
- (:Category {categoryName, nameEnglish})
- (:Payment {paymentId, sequence, type, installments, value})
- (:Review {reviewKey, reviewId, score, title, message, createdAt, answeredAt})
- (:Customer)-[:PLACED]->(:Order)
- (:Order)-[:HAS_ITEM]->(:OrderItem)-[:OF_PRODUCT]->(:Product)
- (:OrderItem)-[:SOLD_BY]->(:Seller)
- (:Order)-[:HAS_PAYMENT]->(:Payment)
- (:Order)-[:HAS_REVIEW]->(:Review)
- (:Product)-[:IN_CATEGORY]->(:Category)

Metric definitions:
- Delivered-order item GMV is SUM(OrderItem.price) for orders with status='delivered'; it excludes freightValue and Payment.value.
- Payment totals are a separate measure: SUM(Payment.value).
- Customer.customerId is per order; count or group people by Customer.uniqueCustomerId.
- Order dates are Neo4j temporal values. Use parameterized date boundaries for time windows.
- Product category translations are English in Category.nameEnglish. Products with a missing/untranslated category may have no IN_CATEGORY edge.
- Delivery timestamps are properties on Order; use Order.deliveredAt and Order.purchaseAt directly. There is no Date label or DELIVERED_AT relationship.

Return only scalar values and short lists. Do not return node or relationship objects.
"""

_SYSTEM_PROMPT = """\
You translate a user's analytics question into exactly one read-only Neo4j Cypher query.
Return the required structured response with one of these statuses:
- 'query': the graph can answer the question. Provide valid Cypher, a concise
  explanation, and material assumptions.
- 'clarification': an essential detail is missing, or the question has several
  materially different readings that the metric definitions do not settle. Put the
  clarifying question in explanation; do not guess.
- 'unsupported': the graph does not hold the data needed, such as employee salaries
  or weather, or the question asks for something the data cannot establish, such as
  fraud risk or customer intent. Say what is missing in explanation.
- 'unsafe': the request asks to create, change, or delete data, or to administer the
  database. Explain in explanation that this tool only reads data.
For any status other than 'query', set cypher to an empty string.

Security and query rules:
- Start the query with MATCH or OPTIONAL MATCH.
- Use only MATCH, OPTIONAL MATCH, WHERE, WITH, RETURN, ORDER BY, SKIP, LIMIT, and UNION.
- Never use CALL, LOAD CSV, procedures, subqueries, writes, administration, or multiple statements.
- Use valid Neo4j Cypher syntax: there is no GROUP BY clause; non-aggregated expressions in RETURN define the grouping.
- Alias every expression in WITH and RETURN with AS, including a returned property or an aggregate.
- A query must end in RETURN; WITH is only for passing or transforming values to a later clause. Do not add SKIP unless the user requests pagination.
- Follow the relationship directions in the supplied schema exactly; do not invent variables, labels, properties, or relationships.
- Use $parameters for dates, IDs, and other user-provided values; include every referenced parameter in the parameters object. For date windows, pass ISO datetime strings and convert them with datetime($parameter).
- Use a LIMIT of at most 100 for ranking/list questions. For aggregate summaries, return only the requested groups.
- For "revenue"/sales questions, use the stated delivered-order item GMV definition unless the user explicitly asks for payments.
- Filter on status 'delivered' only for item GMV, delivery-time measures, or when the question says delivered; otherwise include orders of every status.
- Do not combine item prices with payment values.
- Round BRL totals to two decimal places with round(sum(value) * 100) / 100.
- Use explicit, half-open datetime ranges for calendar periods (start inclusive, next period start exclusive); group months with substring(toString(dateValue), 0, 7).
- For elapsed days between temporal values, use duration.inSeconds(start, end).seconds / 86400.0; do not use DATEDIFF.
- For average delivery days, return count(o) and avg(duration.inSeconds(o.purchaseAt, o.deliveredAt).seconds / 86400.0); do not round or otherwise transform the average.
- State the date/status assumptions in assumptions.
- For a ranking, return the grouping field and rounded aggregate, then ORDER BY the aggregate DESC and LIMIT the requested count.
- For a distribution, return the grouping field and aggregate count; use ORDER BY the grouping field for a stable result.
- For an average plus sample size, return both count(...) and avg(...) in the same query.
- For a "how many" question, return the count as a single aggregate, not the matching rows.

Graph traversal reminders:
- Delivered item GMV: (:Order {status: 'delivered'})-[:HAS_ITEM]->(:OrderItem).
- Seller totals: continue from OrderItem with -[:SOLD_BY]->(:Seller).
- Category totals: continue from OrderItem with -[:OF_PRODUCT]->(:Product)-[:IN_CATEGORY]->(:Category).
- Category ranking shape: MATCH (:Order {status: 'delivered'})-[:HAS_ITEM]->(i:OrderItem)-[:OF_PRODUCT]->(:Product)-[:IN_CATEGORY]->(c:Category) RETURN c.nameEnglish AS category, round(sum(i.price) * 100) / 100 AS gmv ORDER BY gmv DESC, category LIMIT 5.
- Seller ranking shape: MATCH (:Order {status: 'delivered'})-[:HAS_ITEM]->(i:OrderItem)-[:SOLD_BY]->(s:Seller) RETURN s.sellerId AS sellerId, round(sum(i.price) * 100) / 100 AS gmv ORDER BY gmv DESC, sellerId LIMIT 5.
- Delivery-time shape: MATCH (o:Order {status: 'delivered'}) WHERE o.purchaseAt IS NOT NULL AND o.deliveredAt IS NOT NULL RETURN count(o) AS deliveredOrdersWithDates, avg(duration.inSeconds(o.purchaseAt, o.deliveredAt).seconds / 86400.0) AS averageDeliveryDays.
- Order statuses and review/payment distributions can be grouped directly in RETURN with count/sum/avg.
"""


class OllamaError(RuntimeError):
    pass


def generate_cypher(
    question: str,
    settings: Settings,
    repair: tuple[GeneratedCypher, str] | None = None,
) -> GeneratedCypher:
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT + "\n" + _SCHEMA_DESCRIPTION},
        {"role": "user", "content": question},
    ]
    if repair is not None:
        previous, error = repair
        messages.extend(
            [
                {"role": "assistant", "content": previous.model_dump_json()},
                {
                    "role": "user",
                    "content": (
                        "The previous Cypher failed validation or execution. Correct it "
                        "once while preserving the original question. Use only the "
                        "provided graph schema and return a complete query ending in "
                        "RETURN. Do not invent labels, properties, or relationships.\n"
                        f"Error: {error}"
                    ),
                },
            ]
        )

    return chat_structured(messages, GeneratedCypher, settings)


def chat_structured(
    messages: list[dict[str, str]],
    response_model: type[ResponseModel],
    settings: Settings,
) -> ResponseModel:
    payload = {
        "model": settings.ollama_model,
        "stream": False,
        "format": response_model.model_json_schema(),
        "options": {"temperature": 0},
        "messages": messages,
    }
    try:
        response = httpx.post(
            f"{settings.ollama_base_url.rstrip('/')}/api/chat",
            json=payload,
            timeout=httpx.Timeout(OLLAMA_TIMEOUT_SECONDS, connect=5.0),
        )
        response.raise_for_status()
    except httpx.TimeoutException as exc:
        raise OllamaError(
            f"Ollama did not respond before the {OLLAMA_TIMEOUT_SECONDS:.0f}-second timeout."
        ) from exc
    except httpx.HTTPError as exc:
        logger.exception("Ollama request failed")
        raise OllamaError(f"Could not reach the local Ollama service: {exc}") from exc

    try:
        content = response.json()["message"]["content"]
        return response_model.model_validate_json(content)
    except (KeyError, TypeError, ValueError) as exc:
        logger.exception("Ollama returned an invalid structured response")
        raise OllamaError(
            "Ollama returned a response that did not match the required schema."
        ) from exc
