from __future__ import annotations

import json

import httpx
import pandas as pd
import streamlit as st

from app.config import get_settings
from app.evaluation import BENCHMARK_PATH
from app.ollama_client import OLLAMA_TIMEOUT_SECONDS

settings = get_settings()
# One generation plus one correction attempt, each followed by a query run,
# then one call to describe the result.
QUERY_REQUEST_TIMEOUT = (
    3 * OLLAMA_TIMEOUT_SECONDS + 2 * settings.query_timeout_seconds + 30
)


def _error_detail(response: httpx.Response) -> str:
    try:
        return str(response.json().get("detail", response.text))
    except (ValueError, AttributeError):
        return response.text


def _show_attempt(attempt: dict) -> None:
    st.code(attempt["cypher"], language="cypher")
    st.caption(
        f"Passed validation: {attempt['validation_passed']} · "
        f"Error category: {attempt['error_category'] or 'none'}"
    )

st.set_page_config(page_title="Olist Query Studio", layout="wide")
st.title("Olist Query Studio")
st.caption(
    "Ask questions about Olist orders, products, and sellers. Review the query and "
    "results before using them."
)

question = st.text_area(
    "Ask a question",
    placeholder="Which product categories had the highest delivered item sales in 2018?",
    max_chars=500,
)

if st.button("Run query", type="primary", disabled=not question.strip()):
    with st.spinner("Building and running your query..."):
        try:
            response = httpx.post(
                f"{settings.api_base_url.rstrip('/')}/api/query",
                json={"question": question},
                timeout=QUERY_REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            result = response.json()
        except httpx.TimeoutException:
            st.error("The request timed out. Please try again.")
        except httpx.HTTPStatusError as exc:
            detail = _error_detail(exc.response)
            st.error(f"Request failed ({exc.response.status_code}): {detail}")
        except httpx.HTTPError as exc:
            st.error(f"Could not reach the API at {settings.api_base_url}: {exc}")
        else:
            if result["status"] == "clarification":
                st.info(result["explanation"])
            elif result["status"] == "unsupported":
                st.warning(f"This data isn't available: {result['explanation']}")
            elif result["status"] == "unsafe":
                st.error(f"Not run: {result['explanation']}")
            else:
                st.caption(f"Completed in {result['duration_ms']} ms")
                if result["answer"]:
                    st.success(result["answer"])
                    st.caption("Summary of the result rows below; check it against the table.")
                st.subheader("Cypher query")
                st.code(result["cypher"], language="cypher")
                if len(result["attempts"]) > 1:
                    with st.expander("Earlier attempt"):
                        _show_attempt(result["attempts"][0])
                if result["parameters"]:
                    st.caption("Query parameters")
                    st.json(result["parameters"])
                st.write(result["explanation"])
                if result["assumptions"]:
                    with st.expander("Assumptions"):
                        for assumption in result["assumptions"]:
                            st.markdown(f"- {assumption}")
                if result["truncated"]:
                    st.warning(
                        f"Showing the first {settings.max_result_rows} rows. "
                        "Refine the question to narrow the result."
                    )
                for warning in result["warnings"]:
                    st.warning(warning)
                st.subheader(f"Results ({len(result['rows'])} rows)")
                if result["rows"]:
                    st.dataframe(pd.DataFrame(result["rows"]), use_container_width=True)
                else:
                    st.info("The query returned no rows.")

st.divider()
st.subheader("Evaluation")
st.write(
    "Compare query results with verified answers for a fixed set of Olist questions."
)
case_count = len(json.loads(BENCHMARK_PATH.read_text(encoding="utf-8"))["cases"])
case_limit = st.slider(
    "Questions to evaluate", min_value=1, max_value=case_count, value=3
)
allow_correction = st.checkbox(
    "Allow one correction attempt",
    value=True,
    help="Turn off to measure a no-retry baseline.",
)
if st.button("Run evaluation"):
    with st.spinner(f"Evaluating {case_limit} questions..."):
        try:
            response = httpx.post(
                f"{settings.api_base_url.rstrip('/')}/api/evaluate",
                json={"limit": case_limit, "max_attempts": 2 if allow_correction else 1},
                timeout=QUERY_REQUEST_TIMEOUT * case_limit,
            )
            response.raise_for_status()
            evaluation = response.json()
        except httpx.TimeoutException:
            st.error("The benchmark timed out. Try fewer questions or run it again later.")
        except httpx.HTTPStatusError as exc:
            detail = _error_detail(exc.response)
            st.error(f"Benchmark failed ({exc.response.status_code}): {detail}")
        except httpx.HTTPError as exc:
            st.error(f"Could not reach the API at {settings.api_base_url}: {exc}")
        else:
            first, second, third = st.columns(3)
            first.metric(
                "Prepared",
                f"{evaluation['generation_successes']}/{evaluation['total']}",
            )
            second.metric(
                "Executed",
                f"{evaluation['execution_successes']}/{evaluation['total']}",
            )
            third.metric("Matched", f"{evaluation['correct']}/{evaluation['total']}")
            if allow_correction:
                st.caption(
                    f"{evaluation['corrected']} questions needed a correction attempt; "
                    f"{evaluation['recovered']} of them then matched."
                )
            for case in evaluation["cases"]:
                outcome = "Matched" if case["correct"] else "Needs review"
                with st.expander(f"{outcome} · {case['id']}: {case['question']}"):
                    st.write(
                        f"Prepared: {case['generation_success']} · "
                        f"Executed: {case['execution_success']} · "
                        f"Matched: {case['correct']} · "
                        f"Time: {case['duration_ms']} ms"
                    )
                    if case["generated_cypher"]:
                        st.code(case["generated_cypher"], language="cypher")
                    if len(case["attempts"]) > 1:
                        st.caption("Earlier attempt")
                        _show_attempt(case["attempts"][0])
                    if case["error"]:
                        st.error(case["error"])
