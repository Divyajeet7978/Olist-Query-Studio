from __future__ import annotations

from time import perf_counter

from fastapi import FastAPI, HTTPException

from app.answer import describe_result
from app.config import get_settings
from app.evaluation import evaluate_benchmarks
from app.models import (
    EvaluationRequest,
    EvaluationResponse,
    QueryRequest,
    QueryResponse,
)
from app.query_pipeline import generate_and_run
from app.ollama_client import OllamaError

app = FastAPI(
    title="Olist Query Studio",
    version="0.1.0",
    description="Build, validate, and evaluate read-only Cypher queries over Olist data.",
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/query", response_model=QueryResponse)
def query_olist(request: QueryRequest) -> QueryResponse:
    settings = get_settings()
    started_at = perf_counter()
    try:
        execution = generate_and_run(request.question, settings)
    except OllamaError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    generated = execution.generated
    if generated.status != "query":
        return QueryResponse(
            status=generated.status,
            cypher="",
            parameters={},
            explanation=generated.explanation,
            assumptions=generated.assumptions,
            duration_ms=round((perf_counter() - started_at) * 1000),
        )

    if execution.error is not None:
        raise HTTPException(
            status_code=422, detail=str(execution.error)
        ) from execution.error

    rows = execution.rows or []
    return QueryResponse(
        status="query",
        cypher=execution.cypher or "",
        parameters=generated.parameters,
        explanation=generated.explanation,
        assumptions=generated.assumptions,
        answer=describe_result(
            request.question, execution.cypher or "", rows, settings
        ),
        rows=rows,
        truncated=execution.truncated,
        warnings=execution.warnings,
        attempts=execution.attempts,
        duration_ms=round((perf_counter() - started_at) * 1000),
    )


@app.post("/api/evaluate", response_model=EvaluationResponse)
def evaluate(request: EvaluationRequest) -> EvaluationResponse:
    settings = get_settings()
    cases = evaluate_benchmarks(request.limit, settings, request.max_attempts)
    corrected = [case for case in cases if len(case.attempts) > 1]
    return EvaluationResponse(
        total=len(cases),
        generation_successes=sum(case.generation_success for case in cases),
        execution_successes=sum(case.execution_success for case in cases),
        correct=sum(case.correct for case in cases),
        corrected=len(corrected),
        recovered=sum(case.correct for case in corrected),
        cases=cases,
    )
