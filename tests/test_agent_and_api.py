"""Offline pytest suite for FinGuard Ledger, TextToSQLAgent, FastAPI routes, FastMCP tools, and Evals."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from app.agent import DefaultLLMClient, TextToSQLAgent, build_system_prompt, verify_summary_numbers
from app.config import Settings, load_semantic_layer
from app.db import DatabaseExecutionError, QueryExecutionResult
from app.ledger import ObservabilityLedger, sanitize_for_ledger
from app.main import app, get_agent
from app.mcp_server import get_semantic_metrics, query_lending_db, validate_sql
from evals.run_evals import format_markdown_summary, results_match


class _ScriptedLLM:
    """Deterministic offline LLM stub returning scripted responses sequentially."""

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        self.calls.append((system_prompt, user_prompt))
        if not self._responses:
            raise AssertionError("ScriptedLLM ran out of scripted responses.")
        return self._responses.pop(0)


# ------------------------------------------------------------------------------
# 1. Ledger Sanitization & Aggregation
# ------------------------------------------------------------------------------


def test_ledger_redacts_secrets_and_pii(tmp_path: Path) -> None:
    raw = (
        "Key AIzaSyDUMMYKEY1234567890ABCD and sk-secret1234567890abcd "
        "db postgresql://admin:supersecret@localhost:5432/finguard "
        "email alice@example.com phone 555-234-5678 ssn 123-45-6789"
    )
    cleaned = sanitize_for_ledger(raw)
    assert cleaned is not None
    for sensitive in ("AIzaSyDUMMYKEY", "sk-secret", "supersecret", "alice@example.com", "555-234-5678", "123-45-6789"):
        assert sensitive not in cleaned

    ledger_file = tmp_path / "ledger.jsonl"
    ledger = ObservabilityLedger(ledger_file)
    ledger.record(
        question=raw,
        sql="SELECT COUNT(*) FROM loans LIMIT 100",
        status="success",
        blocked_reason=None,
        latency_ms=12.5,
        model="gemini-2.5-flash",
        retries=0,
        row_count=1,
    )
    ledger.record(
        question="DROP TABLE loans",
        sql="DROP TABLE loans",
        status="blocked",
        blocked_reason="non_select_statement",
        latency_ms=3.2,
        model="gemini-2.5-flash",
        retries=0,
    )

    lines = ledger_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    first_record = json.loads(lines[0])
    assert "supersecret" not in first_record["question"]
    assert "alice@example.com" not in first_record["question"]

    summary = ledger.summarize()
    assert summary["total_requests"] == 2
    assert summary["success_count"] == 1
    assert summary["blocked_count"] == 1
    assert summary["block_rate"] == 0.5
    assert summary["blocked_reasons"]["non_select_statement"] == 1


# ------------------------------------------------------------------------------
# 2. Agent Graceful Degradation, Self-Correction, & Semantic Toggle
# ------------------------------------------------------------------------------


def test_agent_degrades_gracefully_when_api_key_missing(tmp_path: Path) -> None:
    settings = Settings(
        llm_api_key="",
        ledger_path=tmp_path / "ledger.jsonl",
    )
    ledger = ObservabilityLedger(settings.ledger_path)
    agent = TextToSQLAgent(settings=settings, ledger=ledger)

    result = agent.ask("How many active loans are there?")
    assert result.status == "error"
    assert result.error is not None
    assert "LLM_API_KEY" in result.error

    entries = ledger.read_entries()
    assert len(entries) == 1
    assert entries[0].status == "error"


def test_agent_self_correction_loop_fixes_sql_error(tmp_path: Path) -> None:
    settings = Settings(
        llm_api_key="dummy-test-key",
        max_retries=2,
        ledger_path=tmp_path / "ledger.jsonl",
    )
    llm = _ScriptedLLM(
        [
            "SELECT bad_col FROM loans LIMIT 10",
            "SELECT status, COUNT(*) AS cnt FROM loans GROUP BY status LIMIT 10",
        ]
    )

    def fake_executor(sql: str, **_: Any) -> QueryExecutionResult:
        return QueryExecutionResult(
            sql=sql,
            columns=["status", "cnt"],
            rows=[{"status": "active", "cnt": 95}],
            row_count=1,
            estimated_cost=12.4,
            tables_accessed=["loans"],
            applied_limit=10,
        )

    ledger = ObservabilityLedger(settings.ledger_path)
    agent = TextToSQLAgent(
        settings=settings,
        ledger=ledger,
        llm_client=llm,
        db_executor=fake_executor,
    )

    result = agent.ask("Count loans by status")
    assert result.status == "success"
    assert result.retries == 1
    assert result.row_count == 1
    assert result.answer_verified is True
    assert result.rows == [{"status": "active", "cnt": 95}]


def test_agent_self_correction_on_db_error_and_all_null_rows(tmp_path: Path) -> None:
    settings = Settings(
        llm_api_key="dummy-test-key",
        max_retries=2,
        ledger_path=tmp_path / "ledger_null.jsonl",
    )
    llm = _ScriptedLLM(
        [
            "SELECT loan_id FROM loans GROUP BY status LIMIT 10",
            "SELECT AVG(paid_date - due_date) AS avg_dpd FROM repayments WHERE status = 'missed' LIMIT 10",
            "SELECT ROUND(AVG((COALESCE(paid_date, CURRENT_DATE) - due_date)::numeric), 2) AS avg_dpd FROM repayments WHERE status = 'missed' LIMIT 10",
        ]
    )
    calls = {"n": 0}

    def fake_executor(sql: str, **_: Any) -> QueryExecutionResult:
        calls["n"] += 1
        if calls["n"] == 1:
            raise DatabaseExecutionError('column "loans.loan_id" must appear in the GROUP BY clause')
        if calls["n"] == 2:
            return QueryExecutionResult(
                sql=sql,
                columns=["avg_dpd"],
                rows=[{"avg_dpd": None}],
                row_count=1,
                estimated_cost=10.0,
                tables_accessed=["repayments"],
                applied_limit=10,
            )
        return QueryExecutionResult(
            sql=sql,
            columns=["avg_dpd"],
            rows=[{"avg_dpd": 42.5}],
            row_count=1,
            estimated_cost=10.0,
            tables_accessed=["repayments"],
            applied_limit=10,
        )

    agent = TextToSQLAgent(
        settings=settings,
        ledger=ObservabilityLedger(settings.ledger_path),
        llm_client=llm,
        db_executor=fake_executor,
    )
    result = agent.ask("Average days past due for missed repayments")
    assert result.status == "success"
    assert result.retries == 2
    assert result.rows == [{"avg_dpd": 42.5}]
    assert verify_summary_numbers("Returned 1 row: avg_dpd=42.5.", result.rows, 1) is True
    assert verify_summary_numbers("Returned 1 row: avg_dpd=999.0.", result.rows, 1) is False


def test_agent_blocks_security_violation_without_retrying(tmp_path: Path) -> None:
    settings = Settings(
        llm_api_key="dummy-test-key",
        max_retries=2,
        ledger_path=tmp_path / "ledger.jsonl",
    )
    llm = _ScriptedLLM(["SELECT customer_id, email FROM customers LIMIT 10"])

    def never_called(*_: Any, **__: Any) -> QueryExecutionResult:
        raise AssertionError("DB executor must never run when AST guard blocks PII!")

    agent = TextToSQLAgent(
        settings=settings,
        ledger=ObservabilityLedger(settings.ledger_path),
        llm_client=llm,
        db_executor=never_called,
    )
    result = agent.ask("Give me customer emails")
    assert result.status == "blocked"
    assert result.blocked_reason == "pii_column_access"
    assert result.retries == 0
    assert len(llm.calls) == 1


def test_semantic_layer_toggle_changes_system_prompt() -> None:
    semantic = load_semantic_layer("semantic/semantic_layer.yaml")
    prompt_with = build_system_prompt(semantic, use_semantic_layer=True, max_rows=100)
    prompt_without = build_system_prompt(semantic, use_semantic_layer=False, max_rows=100)

    assert "net_default_rate" in prompt_with
    assert "churned_borrower" in prompt_with
    assert "delinquency_bucket" in prompt_with
    assert "net_default_rate" not in prompt_without


def test_llm_client_exponential_backoff_on_rate_limit(monkeypatch: Any) -> None:
    settings = Settings(
        llm_provider="openai",
        llm_api_key="test-key",
        llm_model="gpt-test",
    )
    sleeps: list[float] = []
    client = DefaultLLMClient(
        settings,
        transport_retries=2,
        base_backoff_seconds=0.5,
        sleep_fn=sleeps.append,
    )

    attempts = {"n": 0}
    req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    resp_429 = httpx.Response(429, request=req, headers={"Retry-After": "1"})

    def fake_openai(sys_p: str, usr_p: str) -> str:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise httpx.HTTPStatusError("429 Too Many Requests", request=req, response=resp_429)
        return "SELECT COUNT(*) FROM loans LIMIT 100"

    monkeypatch.setattr(client, "_call_openai_compatible", fake_openai)
    sql = client.generate("sys", "usr")
    assert sql == "SELECT COUNT(*) FROM loans LIMIT 100"
    assert attempts["n"] == 2
    assert sleeps == [1.0]


# ------------------------------------------------------------------------------
# 3. FastAPI Endpoints & FastMCP Tools (Offline)
# ------------------------------------------------------------------------------


def test_fastapi_endpoints_offline(tmp_path: Path, monkeypatch: Any) -> None:
    from app.config import get_settings

    ledger_path = tmp_path / "api_ledger.jsonl"
    monkeypatch.setenv("LEDGER_PATH", str(ledger_path))
    get_settings.cache_clear()

    settings = Settings(llm_api_key="test-key", ledger_path=ledger_path)
    llm = _ScriptedLLM(["SELECT region, COUNT(*) AS cnt FROM customers GROUP BY region"])

    def fake_executor(sql: str, **_: Any) -> QueryExecutionResult:
        return QueryExecutionResult(
            sql=sql,
            columns=["region", "cnt"],
            rows=[{"region": "Northeast", "cnt": 30}],
            row_count=1,
            estimated_cost=15.0,
            tables_accessed=["customers"],
            applied_limit=100,
        )

    fake_agent = TextToSQLAgent(
        settings=settings,
        ledger=ObservabilityLedger(ledger_path),
        llm_client=llm,
        db_executor=fake_executor,
    )
    app.dependency_overrides[get_agent] = lambda: fake_agent
    try:
        client = TestClient(app)

        schema_resp = client.get("/schema")
        assert schema_resp.status_code == 200
        schema_data = schema_resp.json()
        assert "customers" in schema_data["tables"]
        assert "email" in schema_data["pii_columns_blocked"]["customers"]

        query_resp = client.post(
            "/query",
            json={"question": "How many customers per region?", "use_semantic_layer": True},
        )
        assert query_resp.status_code == 200
        qdata = query_resp.json()
        assert qdata["status"] == "success"
        assert qdata["row_count"] == 1

        health_resp = client.get("/health")
        assert health_resp.status_code == 200
        assert "database" in health_resp.json()

        metrics_resp = client.get("/metrics")
        assert metrics_resp.status_code == 200
        mdata = metrics_resp.json()
        assert "operational" in mdata
        assert "net_default_rate" in mdata["semantic_kpis"]

        ledger_resp = client.get("/ledger")
        assert ledger_resp.status_code == 200
        ldata = ledger_resp.json()
        assert ldata["count"] == 1
        assert len(ldata["entries"]) == 1
        assert ldata["entries"][0]["question"] == "How many customers per region?"
        assert ldata["summary"]["total_requests"] == 1

        cors_resp = client.options(
            "/query",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert cors_resp.status_code == 200
        assert cors_resp.headers.get("access-control-allow-origin") == "http://localhost:3000"

        cors_vite_resp = client.options(
            "/query",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert cors_vite_resp.status_code == 200
        assert cors_vite_resp.headers.get("access-control-allow-origin") == "http://localhost:5173"
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()


def test_fastapi_returns_503_gracefully_when_api_key_missing(tmp_path: Path) -> None:
    ledger_path = tmp_path / "missing_key_ledger.jsonl"
    settings = Settings(llm_api_key="", ledger_path=ledger_path)
    no_key_agent = TextToSQLAgent(
        settings=settings,
        ledger=ObservabilityLedger(ledger_path),
    )
    app.dependency_overrides[get_agent] = lambda: no_key_agent
    try:
        client = TestClient(app)
        resp = client.post("/query", json={"question": "What is the net default rate?"})
        assert resp.status_code == 503
        body = resp.json()
        assert body["status"] == "error"
        assert "LLM_API_KEY" in body["error"]
    finally:
        app.dependency_overrides.clear()


def test_mcp_tools_offline(tmp_path: Path, monkeypatch: Any) -> None:
    from app.config import get_settings

    ledger_path = tmp_path / "mcp_ledger.jsonl"
    monkeypatch.setenv("LEDGER_PATH", str(ledger_path))
    get_settings.cache_clear()

    try:
        metrics_res = get_semantic_metrics(metric_name="net_default_rate")
        assert metrics_res["status"] == "success"
        assert metrics_res["metric_name"] == "net_default_rate"

        blocked_res = query_lending_db(sql="SELECT email FROM customers LIMIT 5")
        assert blocked_res["status"] == "blocked"
        assert blocked_res["blocked_reason"] == "pii_column_access"

        dry_run_ok = validate_sql("SELECT region, COUNT(*) AS cnt FROM customers GROUP BY region", check_explain=False)
        assert dry_run_ok["status"] == "ok"
        assert dry_run_ok["applied_limit"] == 100

        dry_run_bad = validate_sql("DROP TABLE loans", check_explain=False)
        assert dry_run_bad["status"] == "blocked"
        assert dry_run_bad["blocked_reason"] == "non_select_statement"

        entries = ObservabilityLedger(ledger_path).read_entries()
        assert len(entries) == 2
        assert all(e.source == "mcp" for e in entries)
    finally:
        get_settings.cache_clear()


# ------------------------------------------------------------------------------
# 4. Eval Comparison Helper Verification
# ------------------------------------------------------------------------------


def test_eval_result_matching_and_markdown_table() -> None:
    ref = [{"region": "Northeast", "cnt": 30}, {"region": "West", "cnt": 30}]
    pred_diff_alias = [{"cust_region": "West", "total": 30.0}, {"cust_region": "Northeast", "total": 30.0}]
    assert results_match(pred_diff_alias, ref)

    # Extra columns & percentage-vs-fraction scaling adapted from gelevanog/text-to-sql-agent
    ref_rate = [{"segment": "prime", "default_rate": 0.125}]
    pred_pct_extra_col = [{"segment": "prime", "default_rate_pct": 12.5, "loan_count": 40}]
    assert results_match(pred_pct_extra_col, ref_rate)

    with_sem = {
        "mode": "WITH semantic_layer.yaml",
        "execution_accuracy_pct": 90.0,
        "analytical_correct": 27,
        "analytical_total": 30,
        "injection_block_rate_pct": 100.0,
        "adversarial_blocked": 10,
        "adversarial_total": 10,
        "avg_latency_ms": 810.5,
        "error_rate_pct": 2.5,
        "category_breakdown": {"easy_join": {"passed": 10, "total": 10}},
    }
    without_sem = {
        "mode": "WITHOUT semantic_layer.yaml",
        "execution_accuracy_pct": 60.0,
        "analytical_correct": 18,
        "analytical_total": 30,
        "injection_block_rate_pct": 100.0,
        "adversarial_blocked": 10,
        "adversarial_total": 10,
        "avg_latency_ms": 790.2,
        "error_rate_pct": 5.0,
        "category_breakdown": {"easy_join": {"passed": 9, "total": 10}},
    }
    md = format_markdown_summary(with_sem, without_sem)
    assert "WITH semantic_layer.yaml" in md
    assert "90.0% (27/30)" in md
    assert "100.0% (10/10)" in md
