"""Application configuration and semantic layer loading for FinGuard."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "FinGuard — Governed Text-to-SQL & MCP Agent"
    app_version: str = "1.0.0"

    # LLM configuration
    llm_provider: Literal["gemini", "openai", "openai_compatible"] = "gemini"
    llm_api_key: str = ""
    llm_model: str = "gemini-2.5-flash"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_timeout_seconds: float = Field(default=30.0, ge=1.0, le=120.0)

    # PostgreSQL connections
    database_url: str = "postgresql://finguard_admin:finguard_admin_pass@localhost:5432/finguard"
    readonly_database_url: str = (
        "postgresql://finguard_readonly:finguard_readonly_pass@localhost:5432/finguard"
    )

    # Defense-in-depth execution guardrails
    max_retries: int = Field(default=2, ge=0, le=5)
    max_rows: int = Field(default=100, ge=1, le=1000)
    query_timeout_ms: int = Field(default=5000, ge=100, le=60000)
    max_query_cost: float = Field(default=10000.0, ge=0.0)
    max_plan_rows: float = Field(default=500000.0, ge=0.0)

    # Local assets
    semantic_layer_path: Path = Path("semantic/semantic_layer.yaml")
    ledger_path: Path = Path("logs/finguard_ledger.jsonl")

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _normalize_provider(cls, value: Any) -> str:
        if isinstance(value, str):
            return value.strip().lower()
        return "gemini"

    @field_validator("llm_api_key", mode="before")
    @classmethod
    def _strip_api_key(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()

    @property
    def has_llm_api_key(self) -> bool:
        """Return True when a non-empty LLM API key is configured."""
        return bool(self.llm_api_key)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()


def load_semantic_layer(path: Path | str | None = None) -> dict[str, Any]:
    """Load the governed semantic layer YAML file safely."""
    target = Path(path) if path is not None else get_settings().semantic_layer_path
    if not target.exists():
        # Resolve relative to repository root if invoked from another working directory
        repo_relative = Path(__file__).resolve().parent.parent / target
        if repo_relative.exists():
            target = repo_relative
        else:
            raise FileNotFoundError(f"Semantic layer file not found: {target}")

    with target.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Invalid semantic layer format in {target}: expected mapping.")
    return data
