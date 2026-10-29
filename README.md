# Olist Query Studio

A local natural-language-to-Cypher workbench for the Olist Brazilian e-commerce dataset. Ask an analytics question, inspect the Cypher and parameters, and compare the result with a small set of verified answers.

## How it works

- Streamlit presents the query form, results, and evaluation.
- FastAPI provides `/api/query`, `/api/evaluate`, and `/health`.
- Ollama produces structured Cypher using the graph schema and metric definitions.
- After a query runs, Ollama describes the result in a sentence. Every number in the sentence must match a result value or the question; otherwise the sentence is dropped and only the table is shown.
- Neo4j stores the Olist graph and enforces read-only access for the application account.

The benchmark cases and expected results are in [`olist_benchmarks.json`](./olist_benchmarks.json). Item GMV means the sum of item prices for delivered orders; freight and payment totals are separate measures.

## Live application screenshots

These screenshots were captured from a real Streamlit request to the local
Ollama model and Neo4j Olist graph:

![Olist Query Studio returning a live natural-language query result](docs/screenshots/olist-live-query.png)

![Generated Cypher and the returned Neo4j result row](docs/screenshots/olist-live-query-results.png)

For the question “How many orders were delivered?”, the app generated a
read-only Cypher query and returned **96,478**. The UI showed 6,975 ms for that
individual request; latency varies, so this is not a latency benchmark.

## Verified benchmark result

With the current prompt, `qwen2.5-coder:7b` matched the expected results for
**91 of 112 questions (81.3%)**, up from 82 of 112 (73.2%) at commit `dde2911`.
This is the measured result for this benchmark snapshot, not a guarantee of
correctness for other datasets or questions. The suite's expected answers are
tied to the imported Olist graph; generated Cypher and assumptions should still
be reviewed.

| Run | Tuning half | Check half | All 112 |
|---|---|---|---|
| Commit `dde2911` | 44/56 | 38/56 | 82/112 |
| Current prompt | 49/56 | 42/56 | 91/112 |

**The prompt was tuned against this benchmark.** The 112 cases were split by
sorting their ids on SHA-256 hash. For the first 56, the generated queries were
compared with the reference queries; for the other 56, only the totals were
read. The added rules are general: temporal accessors such as
`o.purchaseAt.year`, binding every referenced variable, `count(DISTINCT ...)`
for "how many different", per-entity averages through `WITH`, datetime literals
for calendar periods, the `PLACED` direction for customer location, and the
stored `Order.status` and `Payment.type` values. They were still chosen by
reading benchmark misses, so the check half's rise from 38 to 42 is the fairer
estimate of the gain on new questions. Before this tuning, the prompt already
included ranking and delivery-time query shapes that resemble benchmark
questions.

Newer models were tried on the tuning half with the same structured output,
4,096-token context, and thinking turned off:

| Model | Original prompt | Tuned prompt |
|---|---|---|
| `qwen2.5-coder:7b` | 44/56 | 49/56 |
| `qwen3:8b` | 43/56 | 45/56 |
| `qwen3.5:9b` | 33/56 | not run |

`qwen3:8b` and `qwen3.5:9b` are reasoning models. With thinking on, one
question took several times longer on the test machine (about 78 seconds for
`qwen3.5:9b`), which is too slow for an interactive tool, so they were compared
with thinking off. `qwen2.5-coder:7b` remains the default.

## Requirements

- Python 3.10 or later
- Neo4j Desktop with the Olist database running locally
- Ollama with `qwen2.5-coder:7b` available

Ollama runs locally; this project does not require an external model API key.
Requests use a 4,096-token context (`OLLAMA_NUM_CTX`), which keeps a 7–8B model
entirely on an 8 GB GPU, and turn off model thinking (`OLLAMA_THINK=false`).

## Setup

From the project directory, create the virtual environment and install dependencies:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

If the model is not installed yet:

```powershell
ollama pull qwen2.5-coder:7b
```

Create the app's read-only Neo4j account:

```powershell
.\.venv\Scripts\python.exe scripts\setup_readonly_user.py
```

Enter the Neo4j administrator password and the new `olist_reader` password at the hidden prompts. The script grants the app role database access and graph `MATCH` privileges, then writes the connection settings to `.env`. The administrator password is not saved. Keep `.env` private; it is ignored by Git.

## Run

Start the API in one terminal:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

Start Streamlit in another:

```powershell
.\.venv\Scripts\python.exe -m streamlit run ui\streamlit_app.py
```

Open the Streamlit URL printed in the terminal, usually `http://localhost:8501`. FastAPI's API documentation is available at `http://localhost:8000/docs`.

## Query safeguards

- Only queries beginning with `MATCH` or `OPTIONAL MATCH` are accepted.
- The validator rejects writes, procedure calls, CSV loading, comments, escaped identifiers, and multiple statements.
- Neo4j access uses a dedicated account with only `ACCESS` and `MATCH` privileges.
- Queries run in read mode with a transaction timeout; the response contains at most 200 rows.
- Each query is first checked with `EXPLAIN`; one that names a label, relationship type, or property key missing from the database is rejected instead of silently returning no data.
- A query that reads a property from the wrong node label, or follows a relationship in a direction the graph does not have, is rejected before it runs, so the correction attempt can fix it.
- If a query fails validation or execution, the app makes one correction attempt, then validates and runs the revised query through the same safeguards.
- The model may decline instead of writing a query: `clarification` when the question is missing a detail or has several readings, `unsupported` when the graph lacks the data or cannot establish the answer (for example salaries or fraud risk), and `unsafe` when the request asks to change data. Declined requests are never run.

The validator is a secondary check. Neo4j's privileges are the write barrier.

## Evaluation

The evaluation endpoint reports query preparation, execution, and result matching separately. Numeric values use a small tolerance. Column names and column order do not affect matching; row order is ignored for set-like results and checked for ranked results. Cases with an `expectedStatus` instead of expected rows check that the model declines the request with that status.

Every attempt is recorded with its Cypher, whether it passed validation, and an error category (`validation`, `unknown_schema`, `wrong_label_property`, `wrong_direction`, `database`, or `empty_column`) rather than the raw error text. The evaluation reports how many questions needed a correction and how many of those then matched. Pass `"max_attempts": 1` to `/api/evaluate`, or clear the checkbox in the UI, to measure a no-retry baseline with the same safeguards.

Run the tests with `.\.venv\Scripts\python.exe -m pytest`. When the local Neo4j database is reachable, the integration tests also run every benchmark's `referenceCypher` and confirm it still returns the expected rows, which catches drift after a re-import; otherwise they are skipped.

The benchmark covers orders, delivery, customers, sellers, products, payments, and reviews, and is tied to this imported dataset. Passing it does not establish that every generated query is correct; review the Cypher and assumptions for questions outside the benchmark.

## Dataset

The Olist public dataset is not included. Obtain it separately and review its license before redistributing the data. Benchmark values are derived from the dataset.

The current graph omits geolocation, and category relationships are absent for products with missing or untranslated category values.
