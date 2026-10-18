from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")


@dataclass(frozen=True)
class Settings:
    neo4j_uri: str = os.getenv("NEO4J_URI", "bolt://localhost:7687")
    neo4j_database: str = os.getenv("NEO4J_DATABASE", "neo4j")
    neo4j_username: str = os.getenv("NEO4J_USERNAME", "olist_reader")
    neo4j_password: str = os.getenv("NEO4J_PASSWORD", "")
    ollama_base_url: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    ollama_model: str = os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b")
    api_base_url: str = os.getenv("API_BASE_URL", "http://localhost:8000")
    query_timeout_seconds: float = float(os.getenv("QUERY_TIMEOUT_SECONDS", "15"))
    max_result_rows: int = int(os.getenv("MAX_RESULT_ROWS", "200"))


def get_settings() -> Settings:
    return Settings()
