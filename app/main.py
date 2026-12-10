"""FastAPI backend exposing `/health`, `/query`, `/schema`, and `/metrics` endpoints."""

from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
from typing import Any

from fastapi import Depends, FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.agent import AgentResult, TextToSQLAgent
from app.config import Settings, get_settings, load_semantic_layer
from app.db import build_schema_catalog, check_db_health
from app.ledger import LedgerEntry, ObservabilityLedger
from app.sql_guard import SQLGuard


class QueryRequest(BaseModel):
    """Natural-language analytics request payload."""

    question: str = Field(..., min_length=1, max_length=2000)
    use_semantic_layer: bool = True
    region_scope: str | None = Field(
        default=None,
        description="Optional region for PostgreSQL RLS policy ('Northeast', 'Midwest', 'South', 'West').",
    )


class HealthResponse(BaseModel):
    """Service readiness and dependency health response."""

    status: str
    app_name: str
    version: str
    database: dict[str, Any]
    llm_configured: bool
    llm_provider: str
    llm_model: str
    timestamp: str


class LedgerResponse(BaseModel):
    """Latest audit ledger entries and aggregated operational summary."""

    entries: list[LedgerEntry]
    count: int
    summary: dict[str, Any]


@lru_cache(maxsize=1)
def _get_agent_singleton() -> TextToSQLAgent:
    settings = get_settings()
    guard = SQLGuard(
        max_rows=settings.max_rows,
        max_query_cost=settings.max_query_cost,
        max_plan_rows=settings.max_plan_rows,
    )
    ledger = ObservabilityLedger(settings.ledger_path)
    return TextToSQLAgent(settings=settings, sql_guard=guard, ledger=ledger)


def get_agent() -> TextToSQLAgent:
    """FastAPI dependency returning the TextToSQLAgent instance."""
    return _get_agent_singleton()


def create_app() -> FastAPI:
    """Create and configure the FinGuard FastAPI application."""
    settings = get_settings()
    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "Defense-in-depth Text-to-SQL & MCP Agent for governed financial lending analytics."
        ),
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:3000",
            "http://127.0.0.1:3000",
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.get("/health", response_model=HealthResponse, tags=["System"])
    def health(cfg: Settings = Depends(get_settings)) -> HealthResponse:
        db_status = check_db_health(cfg.readonly_database_url)
        overall_status = "ok" if db_status.get("reachable") else "degraded"
        return HealthResponse(
            status=overall_status,
            app_name=cfg.app_name,
            version=cfg.app_version,
            database=db_status,
            llm_configured=cfg.has_llm_api_key,
            llm_provider=cfg.llm_provider,
            llm_model=cfg.llm_model,
            timestamp=datetime.now(timezone.utc).isoformat(),
        )

    @application.post(
        "/query",
        response_model=AgentResult,
        responses={503: {"model": AgentResult}},
        tags=["Analytics"],
    )
    def query(
        payload: QueryRequest,
        agent: TextToSQLAgent = Depends(get_agent),
    ) -> AgentResult | JSONResponse:
        result = agent.ask(
            payload.question,
            use_semantic_layer=payload.use_semantic_layer,
            source="api",
            region_scope=payload.region_scope,
        )
        if result.status == "error" and result.error and (
            "LLM_API_KEY is not configured" in result.error
            or "Unable to connect to PostgreSQL" in result.error
        ):
            return JSONResponse(status_code=503, content=result.model_dump())
        return result

    @application.get("/schema", tags=["Governance"])
    def schema(cfg: Settings = Depends(get_settings)) -> dict[str, Any]:
        semantic_layer = load_semantic_layer(cfg.semantic_layer_path)
        return build_schema_catalog(semantic_layer)

    @application.get("/metrics", tags=["Observability"])
    def metrics(cfg: Settings = Depends(get_settings)) -> dict[str, Any]:
        ledger = ObservabilityLedger(cfg.ledger_path)
        semantic_layer = load_semantic_layer(cfg.semantic_layer_path)
        return {
            "operational": ledger.summarize(),
            "semantic_kpis": semantic_layer.get("kpis", {}),
        }

    @application.get("/ledger", response_model=LedgerResponse, tags=["Observability"])
    def ledger(
        limit: int = Query(default=50, ge=1, le=200),
        cfg: Settings = Depends(get_settings),
    ) -> LedgerResponse:
        audit_ledger = ObservabilityLedger(cfg.ledger_path)
        recent = list(reversed(audit_ledger.read_entries(limit=limit)))
        return LedgerResponse(
            entries=recent,
            count=len(recent),
            summary=audit_ledger.summarize(),
        )

    return application


app = create_app()
