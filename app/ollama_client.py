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
- Order dates are Neo4j temporal values. A missing date is null; test it with IS NULL or IS NOT NULL.
- Product category translations are English in Category.nameEnglish. Products with a missing/untranslated category may have no IN_CATEGORY edge.
- Delivery timestamps are properties on Order; use Order.deliveredAt and Order.purchaseAt directly. There is no Date label or DELIVERED_AT relationship.
- Review timestamps are properties on Review: createdAt and answeredAt.
- Order.status values: 'delivered', 'shipped', 'canceled', 'unavailable', 'invoiced', 'processing', 'created', 'approved'.
- Payment.type values: 'credit_card', 'boleto', 'voucher', 'debit_card', 'not_defined'.
- Products have no name property; identify a product by Product.productId.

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
- Name every node you later reference, e.g. (o:Order) rather than (:Order) when you count or filter o. After WITH, only the variables listed in that WITH remain in scope.
- Use $parameters for IDs and other user-provided text; include every referenced parameter in the parameters object.
- For a calendar period named in the question, write datetime literals, e.g. o.purchaseAt >= datetime('2017-01-01T00:00:00') AND o.purchaseAt < datetime('2018-01-01T00:00:00'); never compare a temporal property for equality.
- Use a LIMIT of at most 100 for ranking/list questions. For aggregate summaries, return only the requested groups.
- For "revenue"/sales questions, use the stated delivered-order item GMV definition unless the user explicitly asks for payments.
- Filter on status 'delivered' only for item GMV, delivery-time measures, or when the question says delivered; otherwise include orders of every status.
- Do not combine item prices with payment values.
- Round BRL totals to two decimal places with round(sum(value) * 100) / 100.
- Use explicit, half-open datetime ranges for calendar periods (start inclusive, next period start exclusive); group months with substring(toString(dateValue), 0, 7).
- For a year, quarter, or weekday, use the temporal accessors o.purchaseAt.year, o.purchaseAt.quarter, and o.purchaseAt.dayOfWeek (1 = Monday, 6 and 7 = weekend); they return integers. For a time of day use o.purchaseAt.hour (0-23). Never add a date range the question does not mention. Cypher has no year(), month(), or DATEDIFF() functions.
- For elapsed days between temporal values, use duration.inSeconds(start, end).seconds / 86400.0; do not use DATEDIFF.
- For average delivery days, return count(o) and avg(duration.inSeconds(o.purchaseAt, o.deliveredAt).seconds / 86400.0); do not round or otherwise transform the average.
- State the date/status assumptions in assumptions.
- For a ranking, return the grouping field and rounded aggregate, then ORDER BY the aggregate DESC and LIMIT the requested count.
- For a distribution, return the grouping field and aggregate count; use ORDER BY the grouping field for a stable result.
- For an average plus sample size, return both count(...) and avg(...) in the same query.
- For a "how many" question, return the count as a single aggregate, not the matching rows; "how many different X" is count(DISTINCT x).
- Never nest one aggregate inside another. For an average per order, seller, or customer, aggregate per entity in WITH first (WITH o, count(i) AS items), then RETURN avg(items).
- To count groups that meet a threshold, aggregate per group in WITH, filter with WHERE, then RETURN count(...).

Graph traversal reminders:
- Delivered item GMV: (:Order {status: 'delivered'})-[:HAS_ITEM]->(:OrderItem).
- Seller totals: continue from OrderItem with -[:SOLD_BY]->(:Seller).
- Customer location: MATCH (c:Customer)-[:PLACED]->(o:Order) and filter on c.state or c.city; Order has no customer properties.
- Category totals: continue from OrderItem with -[:OF_PRODUCT]->(:Product)-[:IN_CATEGORY]->(:Category).
- Category ranking shape: MATCH (:Order {status: 'delivered'})-[:HAS_ITEM]->(i:OrderItem)-[:OF_PRODUCT]->(:Product)-[:IN_CATEGORY]->(c:Category) RETURN c.nameEnglish AS category, round(sum(i.price) * 100) / 100 AS gmv ORDER BY gmv DESC, category LIMIT 5.
- Seller ranking shape: MATCH (:Order {status: 'delivered'})-[:HAS_ITEM]->(i:OrderItem)-[:SOLD_BY]->(s:Seller) RETURN s.sellerId AS sellerId, round(sum(i.price) * 100) / 100 AS gmv ORDER BY gmv DESC, sellerId LIMIT 5.
- Delivery-time shape: MATCH (o:Order {status: 'delivered'}) WHERE o.purchaseAt IS NOT NULL AND o.deliveredAt IS NOT NULL RETURN count(o) AS deliveredOrdersWithDates, avg(duration.inSeconds(o.purchaseAt, o.deliveredAt).seconds / 86400.0) AS averageDeliveryDays.
- Unrequested filters: when the question does not say delivered, match (o:Order) with no status, e.g. busiest quarter: MATCH (o:Order) RETURN o.purchaseAt.quarter AS quarter, count(o) AS orders ORDER BY orders DESC LIMIT 1.
- Counting orders through items or payments: an order can have several, so use count(DISTINCT o), e.g. MATCH (o:Order)-[:HAS_PAYMENT]->(p:Payment {type: 'boleto'}) RETURN count(DISTINCT o) AS orders.
- Per-entity average shape: MATCH (o:Order)-[:HAS_ITEM]->(i:OrderItem) WITH o, sum(i.freightValue) AS freight RETURN avg(freight) AS averageFreightPerOrder.
- Threshold shape: MATCH (o:Order)-[:HAS_ITEM]->(:OrderItem)-[:OF_PRODUCT]->(p:Product) WITH o, count(DISTINCT p) AS products WHERE products >= 4 RETURN count(o) AS orders.
- Percentage shape, unrounded and over the whole group: MATCH (p:Payment) RETURN 100.0 * count(CASE WHEN p.installments > 1 THEN 1 END) / count(p) AS percentage.
- Absence shape: MATCH (s:Seller) WHERE NOT (s)<-[:SOLD_BY]-(:OrderItem) RETURN count(s) AS sellers.
- Reviews of a product, category, or seller go through the order: MATCH (r:Review)<-[:HAS_REVIEW]-(o:Order)-[:HAS_ITEM]->(i:OrderItem)-[:SOLD_BY]->(s:Seller); count(DISTINCT r).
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
        # The failed query is quoted as a mistake rather than replayed as the
        # assistant's own turn, which a small model tends to repeat unchanged.
        messages[-1]["content"] = (
            f"{question}\n\n"
            f"This earlier query for the question is wrong:\n{previous.cypher}\n"
            f"Problem: {error}\n"
            "Write a corrected query that fixes the problem and still answers the "
            "question. Use only the labels, properties, and relationships in the schema."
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
        "options": {"temperature": 0, "num_ctx": settings.ollama_num_ctx},
        "think": settings.ollama_think,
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
