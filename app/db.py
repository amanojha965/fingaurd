"""PostgreSQL read-only execution, EXPLAIN plan inspection, and schema metadata helpers."""

from __future__ import annotations

import datetime as dt
import decimal
import json
import uuid
from typing import Any
from urllib.parse import urlsplit

import psycopg
from pydantic import BaseModel

from app.sql_guard import SQLGuard


class DatabaseConnectionError(Exception):
    """Raised when PostgreSQL cannot be reached."""


class DatabaseExecutionError(Exception):
    """Raised when a syntactically valid query fails during PostgreSQL planning or execution."""


class QueryExecutionResult(BaseModel):
    """Structured result returned after guarded PostgreSQL execution."""

    sql: str
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    truncated: bool = False
    estimated_cost: float
    estimated_plan_rows: float | None = None
    tables_accessed: list[str]
    applied_limit: int


def redacted_url(url: str) -> str:
    """Return `host:port/db` without embedding user credentials."""
    parts = urlsplit(url)
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.hostname or 'localhost'}{port}{parts.path or ''}"


def _serialize_value(value: Any) -> Any:
    """Convert PostgreSQL Python types into JSON-safe primitives."""
    if value is None:
        return None
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, memoryview)):
        return "<binary>"
    if isinstance(value, (list, tuple)):
        return [_serialize_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _serialize_value(v) for k, v in value.items()}
    return value


def _max_plan_rows(plan_node: dict[str, Any]) -> float:
    """Walk the EXPLAIN plan tree to find the largest estimated row count of any operator."""
    rows = float(plan_node.get("Plan Rows", 0.0))
    for child in plan_node.get("Plans", []) or []:
        if isinstance(child, dict):
            rows = max(rows, _max_plan_rows(child))
    return rows


def extract_plan_metrics_from_explain(raw_explain_payload: Any) -> tuple[float, float]:
    """Parse `(Total Cost, max_plan_rows)` from PostgreSQL `EXPLAIN (FORMAT JSON)` output."""
    payload = raw_explain_payload
    if isinstance(payload, str):
        payload = json.loads(payload)
    if not isinstance(payload, list) or not payload:
        raise DatabaseExecutionError("Unexpected empty EXPLAIN (FORMAT JSON) payload.")
    plan = payload[0].get("Plan")
    if not isinstance(plan, dict) or "Total Cost" not in plan:
        raise DatabaseExecutionError("EXPLAIN output missing 'Plan.Total Cost'.")
    return float(plan["Total Cost"]), _max_plan_rows(plan)


def extract_total_cost_from_explain(raw_explain_payload: Any) -> float:
    """Parse `Total Cost` from PostgreSQL `EXPLAIN (FORMAT JSON)` output."""
    total_cost, _ = extract_plan_metrics_from_explain(raw_explain_payload)
    return total_cost


def explain_query_cost(conn: psycopg.Connection[Any], safe_sql: str) -> tuple[float, float]:
    """Run `EXPLAIN (FORMAT JSON)` inside the active connection and return `(Total Cost, max_plan_rows)`."""
    try:
        with conn.cursor() as cur:
            cur.execute(f"EXPLAIN (FORMAT JSON) {safe_sql}")
            row = cur.fetchone()
    except psycopg.Error as exc:
        raise DatabaseExecutionError(f"{exc}") from exc

    if not row:
        raise DatabaseExecutionError("EXPLAIN returned no rows.")
    return extract_plan_metrics_from_explain(row[0])


def execute_guarded_query(
    raw_sql: str,
    *,
    dsn: str,
    sql_guard: SQLGuard,
    timeout_ms: int = 5000,
    region_scope: str | None = None,
) -> QueryExecutionResult:
    """Validate SQL AST, enforce EXPLAIN cost guard, and execute read-only in a rolled-back transaction."""
    ast_result = sql_guard.validate_ast(raw_sql)

    try:
        with psycopg.connect(dsn, connect_timeout=5) as conn:
            conn.execute("BEGIN READ ONLY")
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT set_config('statement_timeout', %s, true), "
                        "set_config('TimeZone', 'UTC', true), "
                        "set_config('search_path', 'public', true)",
                        (f"{int(timeout_ms)}ms",),
                    )
                    if region_scope:
                        cur.execute(
                            "SELECT set_config('app.allowed_region', %s, true)",
                            (region_scope,),
                        )

                # EXPLAIN (FORMAT JSON) cost + row-explosion guard before execution
                estimated_cost, estimated_plan_rows = sql_guard.check_explain_cost(
                    ast_result.sql,
                    explain_fn=lambda q: explain_query_cost(conn, q),
                )

                try:
                    with conn.cursor() as cur:
                        cur.execute(ast_result.sql)
                        col_names = [desc.name for desc in (cur.description or [])]
                        raw_rows = (
                            cur.fetchmany(sql_guard.max_rows + 1)
                            if cur.description
                            else []
                        )
                except psycopg.Error as exc:
                    raise DatabaseExecutionError(f"{exc}") from exc

                truncated = len(raw_rows) > sql_guard.max_rows
                bounded_rows = raw_rows[: sql_guard.max_rows]
                serialized_rows = [
                    {
                        col_names[idx]: _serialize_value(val)
                        for idx, val in enumerate(row)
                    }
                    for row in bounded_rows
                ]
            finally:
                conn.execute("ROLLBACK")
    except psycopg.OperationalError as exc:
        raise DatabaseConnectionError(
            f"Unable to connect to PostgreSQL read-only database at {redacted_url(dsn)}. "
            "Verify the database service is running and connection settings are valid."
        ) from exc

    return QueryExecutionResult(
        sql=ast_result.sql,
        columns=col_names,
        rows=serialized_rows,
        row_count=len(serialized_rows),
        truncated=truncated,
        estimated_cost=round(estimated_cost, 2),
        estimated_plan_rows=round(estimated_plan_rows, 1) if estimated_plan_rows is not None else None,
        tables_accessed=ast_result.tables_accessed,
        applied_limit=ast_result.applied_limit,
    )


def execute_raw_readonly_sql(
    sql: str,
    *,
    dsn: str,
    timeout_ms: int = 5000,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Execute a trusted evaluation reference SQL query inside a read-only transaction."""
    try:
        with psycopg.connect(dsn, connect_timeout=5) as conn:
            conn.execute("BEGIN READ ONLY")
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT set_config('statement_timeout', %s, true), "
                        "set_config('TimeZone', 'UTC', true)",
                        (f"{int(timeout_ms)}ms",),
                    )
                    cur.execute(sql)
                    col_names = [desc.name for desc in (cur.description or [])]
                    raw_rows = cur.fetchall() if cur.description else []
                    rows = [
                        {col_names[i]: _serialize_value(v) for i, v in enumerate(r)}
                        for r in raw_rows
                    ]
                    return col_names, rows
            finally:
                conn.execute("ROLLBACK")
    except psycopg.OperationalError as exc:
        raise DatabaseConnectionError(
            f"Unable to connect to PostgreSQL database at {redacted_url(dsn)}."
        ) from exc
    except psycopg.Error as exc:
        raise DatabaseExecutionError(f"{exc}") from exc


def check_db_health(dsn: str) -> dict[str, Any]:
    """Verify PostgreSQL connectivity without exposing connection credentials."""
    try:
        with psycopg.connect(dsn, connect_timeout=1) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        return {"status": "ok", "reachable": True, "target": redacted_url(dsn)}
    except Exception as exc:
        return {
            "status": "degraded",
            "reachable": False,
            "target": redacted_url(dsn),
            "detail": type(exc).__name__,
        }


def build_schema_catalog(semantic_layer: dict[str, Any]) -> dict[str, Any]:
    """Build a public, PII-safe schema summary from the semantic layer."""
    tables = semantic_layer.get("tables", {})
    governance = semantic_layer.get("governance", {})
    sanitized_tables: dict[str, Any] = {}

    for table_name, table_info in tables.items():
        if not isinstance(table_info, dict):
            continue
        columns = table_info.get("allowed_columns") or table_info.get("columns") or {}
        sanitized_tables[table_name] = {
            "description": table_info.get("description", ""),
            "primary_key": table_info.get("primary_key"),
            "foreign_keys": table_info.get("foreign_keys", {}),
            "columns": columns,
            "blocked_pii_columns": table_info.get("blocked_pii_columns", []),
        }

    return {
        "dialect": semantic_layer.get("dialect", "postgres"),
        "domain": semantic_layer.get("domain", "financial_lending_analytics"),
        "allowed_tables": governance.get("allowed_tables", list(sanitized_tables.keys())),
        "pii_columns_blocked": governance.get("pii_columns_blocked", {}),
        "row_level_security": {
            "table": "loans",
            "policy": "loans_region_isolation_policy",
            "session_variable": "app.allowed_region",
        },
        "tables": sanitized_tables,
    }
