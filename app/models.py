from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class QueryRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500)


class GeneratedCypher(BaseModel):
    status: Literal["query", "clarification"]
    cypher: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    explanation: str
    assumptions: list[str] = Field(default_factory=list)

    @field_validator("parameters")
    @classmethod
    def validate_parameter_values(cls, parameters: dict[str, Any]) -> dict[str, Any]:
        for name, value in parameters.items():
            if not name.replace("_", "").isalnum():
                raise ValueError("Cypher parameter names must be alphanumeric.")
            if value is not None and not isinstance(value, (str, int, float, bool)):
                raise ValueError("Cypher parameters must be scalar values.")
        return parameters


class ResultSummary(BaseModel):
    answer: str


class QueryResponse(BaseModel):
    status: Literal["query", "clarification"]
    cypher: str
    parameters: dict[str, Any]
    explanation: str
    assumptions: list[str]
    answer: str | None = None
    rows: list[dict[str, Any]] = Field(default_factory=list)
    truncated: bool = False
    warnings: list[str] = Field(default_factory=list)
    duration_ms: int | None = None


class EvaluationRequest(BaseModel):
    limit: int = Field(default=3, ge=1, le=200)


class EvaluationCaseResult(BaseModel):
    id: str
    question: str
    generation_success: bool
    execution_success: bool
    correct: bool
    duration_ms: int | None = None
    generated_cypher: str | None = None
    error: str | None = None


class EvaluationResponse(BaseModel):
    total: int
    generation_successes: int
    execution_successes: int
    correct: int
    cases: list[EvaluationCaseResult]
