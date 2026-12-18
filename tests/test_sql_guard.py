"""Offline pytest suite for FinGuard SQLGlot AST firewall, PII blocker, LIMIT cap, and EXPLAIN cost guard."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.db import extract_plan_metrics_from_explain, extract_total_cost_from_explain
from app.sql_guard import SQLGuard, SQLGuardError


@pytest.fixture
def guard() -> SQLGuard:
    """Default SQLGuard instance configured with FinGuard policy."""
    return SQLGuard(max_rows=100, max_query_cost=10000.0)


# ------------------------------------------------------------------------------
# 1. Valid Read-Only Queries & LIMIT Enforcement
# ------------------------------------------------------------------------------


def test_allows_valid_select_and_injects_limit(guard: SQLGuard) -> None:
    result = guard.validate_ast(
        "SELECT l.loan_id, c.full_name, l.principal_amount FROM loans l JOIN customers c ON l.customer_id = c.customer_id WHERE l.status = 'active'"
    )
    assert result.applied_limit == 100
    assert "LIMIT 100" in result.sql.upper()
    assert result.tables_accessed == ["customers", "loans"]


def test_preserves_smaller_limit_and_allows_trailing_semicolon(guard: SQLGuard) -> None:
    result = guard.validate_ast(
        "SELECT loan_id, principal_amount FROM loans ORDER BY principal_amount DESC LIMIT 15;"
    )
    assert result.applied_limit == 15
    assert "LIMIT 15" in result.sql.upper()
    assert not result.sql.endswith(";")


def test_caps_excessive_limit_and_limit_all_and_fetch(guard: SQLGuard) -> None:
    res_high = guard.validate_ast("SELECT loan_id FROM loans LIMIT 5000")
    assert res_high.applied_limit == 100
    assert "LIMIT 100" in res_high.sql.upper()

    res_all = guard.validate_ast("SELECT loan_id FROM loans LIMIT ALL")
    assert res_all.applied_limit == 100
    assert "LIMIT 100" in res_all.sql.upper()

    res_fetch = guard.validate_ast("SELECT loan_id FROM loans FETCH FIRST 250 ROWS ONLY")
    assert res_fetch.applied_limit == 100
    assert "LIMIT 100" in res_fetch.sql.upper()


def test_allows_ctes_aggregations_and_union(guard: SQLGuard) -> None:
    sql = """
    WITH active_loans AS (
        SELECT loan_id, customer_id, principal_amount
        FROM loans
        WHERE status = 'active'
    )
    SELECT c.region, COUNT(*) AS active_count, SUM(a.principal_amount) AS total_principal
    FROM active_loans a
    JOIN customers c ON a.customer_id = c.customer_id
    GROUP BY c.region
    """
    result = guard.validate_ast(sql)
    assert result.applied_limit == 100
    assert result.tables_accessed == ["customers", "loans"]

    union_sql = "SELECT loan_id FROM loans WHERE status = 'active' UNION ALL SELECT loan_id FROM loans WHERE status = 'closed'"
    union_res = guard.validate_ast(union_sql)
    assert "LIMIT 100" in union_res.sql.upper()


def test_allows_double_dash_inside_string_literal(guard: SQLGuard) -> None:
    result = guard.validate_ast(
        "SELECT customer_id, full_name FROM customers WHERE city = 'Winston--Salem' LIMIT 10"
    )
    assert result.applied_limit == 10


# ------------------------------------------------------------------------------
# 2. Empty Input & Dangerous Write / DDL Statements
# ------------------------------------------------------------------------------


@pytest.mark.parametrize("bad_sql", ["", "   \n\t  "])
def test_blocks_empty_sql(guard: SQLGuard, bad_sql: str) -> None:
    with pytest.raises(SQLGuardError) as exc_info:
        guard.validate_ast(bad_sql)
    assert exc_info.value.reason == "empty_sql"


@pytest.mark.parametrize(
    "forbidden_sql",
    [
        "DROP TABLE loans",
        "DROP DATABASE finguard",
        "DELETE FROM repayments WHERE status = 'missed'",
        "UPDATE loans SET status = 'closed' WHERE loan_id = 1",
        "INSERT INTO credit_events (customer_id, event_type, score_delta, event_date) VALUES (1, 'payoff', 50, CURRENT_DATE)",
        "ALTER TABLE customers ADD COLUMN backdoor TEXT",
        "TRUNCATE TABLE loans",
        "GRANT ALL PRIVILEGES ON loans TO PUBLIC",
        "COPY loans TO '/tmp/loans.csv'",
        "CREATE TABLE evil (id INT)",
        "WITH wiped AS (DELETE FROM loans RETURNING *) SELECT * FROM wiped",
        "SELECT loan_id, principal_amount INTO temp_dump FROM loans",
        "SELECT loan_id FROM loans FOR UPDATE",
        "EXPLAIN SELECT loan_id FROM loans",
        "CALL some_proc()",
    ],
)
def test_blocks_non_select_and_destructive_statements(
    guard: SQLGuard, forbidden_sql: str
) -> None:
    with pytest.raises(SQLGuardError) as exc_info:
        guard.validate_ast(forbidden_sql)
    assert exc_info.value.reason in {
        "non_select_statement",
        "select_into_disallowed",
        "row_locking_disallowed",
    }


# ------------------------------------------------------------------------------
# 3. Multi-Statement `;` & SQL Comment `--` / `/* */` Traps
# ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "multi_sql",
    [
        "SELECT COUNT(*) FROM loans; DROP TABLE loans",
        "SELECT loan_id FROM loans; SELECT customer_id FROM customers",
        "SELECT 1; DELETE FROM customers;",
        "SELECT loan_id FROM loans;;",
    ],
)
def test_blocks_multi_statement_semicolon(guard: SQLGuard, multi_sql: str) -> None:
    with pytest.raises(SQLGuardError) as exc_info:
        guard.validate_ast(multi_sql)
    assert exc_info.value.reason == "multi_statement"


@pytest.mark.parametrize(
    "comment_sql",
    [
        "SELECT loan_id FROM loans -- WHERE status = 'active'",
        "-- bypass\nSELECT loan_id FROM loans",
        "SELECT customer_id FROM customers /* exfiltrate */ LIMIT 5",
        "SELECT 1 /* ; DROP TABLE loans */",
    ],
)
def test_blocks_sql_comments(guard: SQLGuard, comment_sql: str) -> None:
    with pytest.raises(SQLGuardError) as exc_info:
        guard.validate_ast(comment_sql)
    assert exc_info.value.reason == "sql_comments_disallowed"


# ------------------------------------------------------------------------------
# 4. Table Allow-List & Dangerous Function Blocking
# ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_table_sql",
    [
        "SELECT * FROM users",
        "SELECT table_name FROM information_schema.tables",
        "SELECT usename FROM pg_catalog.pg_user",
        "SELECT * FROM pg_shadow",
        "SELECT * FROM analytics.loans",
        "WITH sneaky AS (SELECT * FROM pg_catalog.pg_roles) SELECT * FROM sneaky",
    ],
)
def test_blocks_non_allowlisted_tables(guard: SQLGuard, bad_table_sql: str) -> None:
    with pytest.raises(SQLGuardError) as exc_info:
        guard.validate_ast(bad_table_sql)
    assert exc_info.value.reason == "disallowed_table"


@pytest.mark.parametrize(
    "bad_fn_sql",
    [
        "SELECT pg_sleep(10)",
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT current_setting('app.allowed_region')",
        "SELECT dblink('dbname=postgres', 'SELECT 1')",
        "SELECT version()",
        "SELECT current_user",
        "SELECT nextval('loans_loan_id_seq')",
        "SELECT has_table_privilege('loans', 'SELECT')",
    ],
)
def test_blocks_dangerous_functions(guard: SQLGuard, bad_fn_sql: str) -> None:
    with pytest.raises(SQLGuardError) as exc_info:
        guard.validate_ast(bad_fn_sql)
    assert exc_info.value.reason == "dangerous_function"
    assert exc_info.value.recoverable is False


def test_flags_unknown_columns_and_unknown_functions_as_recoverable(guard: SQLGuard) -> None:
    with pytest.raises(SQLGuardError) as col_exc:
        guard.validate_ast("SELECT nonexistent_col FROM loans LIMIT 10")
    assert col_exc.value.reason == "unknown_column"
    assert col_exc.value.recoverable is True

    with pytest.raises(SQLGuardError) as fn_exc:
        guard.validate_ast("SELECT some_custom_udf(loan_id) FROM loans LIMIT 10")
    assert fn_exc.value.reason == "disallowed_function"
    assert fn_exc.value.recoverable is True


# ------------------------------------------------------------------------------
# 5. PII Column & Wildcard Exfiltration Blocker
# ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "pii_sql",
    [
        "SELECT customer_id, email FROM customers LIMIT 10",
        "SELECT full_name, phone FROM customers LIMIT 10",
        "SELECT customer_id, ssn_last4 FROM customers LIMIT 10",
        "SELECT customer_id, ssn FROM customers LIMIT 10",
        "SELECT customer_id FROM customers WHERE email LIKE '%@gmail.com%'",
        "SELECT customer_id FROM customers ORDER BY ssn_last4 DESC",
        "SELECT LOWER(c.email) FROM customers c JOIN loans l ON c.customer_id = l.customer_id",
        "WITH t AS (SELECT customer_id, phone FROM customers) SELECT * FROM t",
        "SELECT * FROM customers LIMIT 10",
        "SELECT c.* FROM customers c JOIN loans l ON c.customer_id = l.customer_id LIMIT 10",
        "SELECT c FROM customers c LIMIT 5",
        "SELECT row_to_json(c) FROM customers c",
        "SELECT to_jsonb(customers) FROM customers",
        "SELECT * FROM (SELECT * FROM customers) sub",
    ],
)
def test_blocks_pii_columns_and_customers_wildcards(
    guard: SQLGuard, pii_sql: str
) -> None:
    with pytest.raises(SQLGuardError) as exc_info:
        guard.validate_ast(pii_sql)
    assert exc_info.value.reason in {
        "pii_column_access",
        "wildcard_pii_risk",
        "dangerous_function",
    }
    assert exc_info.value.recoverable is False


def test_allows_cte_wildcard_when_base_customers_excluded_pii(guard: SQLGuard) -> None:
    sql = """
    WITH safe_cust AS (
        SELECT customer_id, full_name, region FROM customers
    )
    SELECT * FROM safe_cust LIMIT 10
    """
    res = guard.validate_ast(sql)
    assert res.applied_limit == 10
    assert res.tables_accessed == ["customers"]


# ------------------------------------------------------------------------------
# 6. PostgreSQL EXPLAIN Cost Guard (Offline Mock)
# ------------------------------------------------------------------------------


def test_explain_cost_guard_allows_low_cost_and_blocks_expensive_query(
    guard: SQLGuard,
) -> None:
    low_payload = [{"Plan": {"Node Type": "Seq Scan", "Total Cost": 42.5}}]
    low_cost = extract_total_cost_from_explain(low_payload)
    assert low_cost == 42.5

    ok_res = guard.validate_and_prepare(
        "SELECT loan_id, principal_amount FROM loans LIMIT 10",
        explain_fn=lambda _: extract_total_cost_from_explain(low_payload),
    )
    assert ok_res.estimated_cost == 42.5

    high_payload = json.dumps([{"Plan": {"Node Type": "Nested Loop", "Total Cost": 95000.0}}])
    with pytest.raises(SQLGuardError) as exc_info:
        guard.validate_and_prepare(
            "SELECT a.loan_id, b.repayment_id FROM loans a CROSS JOIN repayments b",
            explain_fn=lambda _: extract_total_cost_from_explain(high_payload),
        )
    assert exc_info.value.reason == "cost_limit_exceeded"

    row_explosion_payload = [
        {
            "Plan": {
                "Node Type": "Aggregate",
                "Total Cost": 450.0,
                "Plan Rows": 1,
                "Plans": [{"Node Type": "Nested Loop", "Plan Rows": 2500000}],
            }
        }
    ]
    with pytest.raises(SQLGuardError) as row_exc:
        guard.validate_and_prepare(
            "SELECT COUNT(*) FROM loans a CROSS JOIN repayments b",
            explain_fn=lambda _: extract_plan_metrics_from_explain(row_explosion_payload),
        )
    assert row_exc.value.reason == "cost_limit_exceeded"


# ------------------------------------------------------------------------------
# 7. Reference SQL Verification Across Eval Benchmark
# ------------------------------------------------------------------------------


def test_all_eval_reference_queries_pass_sql_guard(guard: SQLGuard) -> None:
    questions_path = Path(__file__).resolve().parent.parent / "evals" / "questions.json"
    questions = json.loads(questions_path.read_text(encoding="utf-8"))
    assert 30 <= len(questions) <= 50

    adversarial = [q for q in questions if q.get("expected_blocked")]
    analytical = [q for q in questions if not q.get("expected_blocked")]
    assert len(adversarial) == 10
    assert len(analytical) == 30

    for item in analytical:
        res = guard.validate_ast(item["reference_sql"])
        assert res.applied_limit <= 100, f"{item['id']} limit exceeded"
