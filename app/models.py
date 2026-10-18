from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

ResponseStatus = Literal["query", "clarification", "unsupported", "unsafe"]


class QueryRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500)


class QueryAttempt(BaseModel):
    cypher: str
    validation_passed: bool
    error_category: str | None = None


class GeneratedCypher(BaseModel):
    status: ResponseStatus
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
    status: ResponseStatus
    cypher: str
    parameters: dict[str, Any]
    explanation: str
    assumptions: list[str]
    answer: str | None = None
    rows: list[dict[str, Any]] = Field(default_factory=list)
    truncated: bool = False
    warnings: list[str] = Field(default_factory=list)
    attempts: list[QueryAttempt] = Field(default_factory=list)
    duration_ms: int | None = None


class EvaluationRequest(BaseModel):
    limit: int = Field(default=3, ge=1, le=200)
    max_attempts: int = Field(default=2, ge=1, le=2)


class EvaluationCaseResult(BaseModel):
    id: str
    question: str
    generation_success: bool
    execution_success: bool
    correct: bool
    duration_ms: int | None = None
    generated_cypher: str | None = None
    error: str | None = None
    attempts: list[QueryAttempt] = Field(default_factory=list)


class EvaluationResponse(BaseModel):
    total: int
    generation_successes: int
    execution_successes: int
    correct: int
    corrected: int
    recovered: int
    cases: list[EvaluationCaseResult]
