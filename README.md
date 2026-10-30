# FinGuard — Governed Text-to-SQL & MCP Agent

FinGuard is a production-grade, defense-in-depth **Text-to-SQL & Model Context Protocol (MCP) Agent** tailored for **financial lending & customer retention analytics**. Inspired by multi-layered Text-to-SQL reliability and safety architectures (`gelevanog/text-to-sql-agent`), FinGuard combines deterministic SQL AST firewalling, PII column isolation, PostgreSQL Row-Level Security (RLS), query cost budgeting, a curated semantic layer, bounded self-correction, and structured JSONL audit logging.

---

## Architecture Overview

```mermaid
flowchart TD
    User["User / Analyst / MCP Host"] --> UI["React Frontend (:3000)"]
    UI --> API["FastAPI Backend (/query, /schema, /metrics, /ledger)"]
    User --> API
    User --> MCP["FastMCP Server (query_lending_db, get_semantic_metrics)"]

    API --> Agent["Text-to-SQL Agent (Bounded Retry & Backoff)"]
    MCP --> Agent
    MCP --> Guard

    Semantic["semantic/semantic_layer.yaml (KPIs & Governance Rules)"] -. "Toggleable Context" .-> Agent
    Agent --> LLM["LLM Client (Gemini / OpenAI-Compatible)"]
    Agent --> Guard["app/sql_guard.py (SQLGlot AST Firewall)"]

    Guard -->|"1. Reject Comments, Multi-Stmt, Non-SELECT"| Block["Blocked + Audit Log"]
    Guard -->|"2. Table Allow-List & PII Blocker"| Block
    Guard -->|"3. Mandatory LIMIT <= 100"| Explain["EXPLAIN (FORMAT JSON) Cost Guard"]
    Explain -->|"Total Cost > MAX_QUERY_COST"| Block
    Explain -->|"Cost Within Budget"| PG["PostgreSQL 16 (finguard_readonly + RLS)"]

    Agent --> Ledger["app/ledger.py (JSONL Observability Ledger)"]
    MCP --> Ledger
```

### Defense-in-Depth Security Layers
1. **Prompt Hardening**: Untrusted user input is isolated in `<user_question>` tags; system instructions enforce read-only PostgreSQL output without comments or PII.
2. **SQLGlot AST Firewall (`app/sql_guard.py`)**:
   - Parses every query in PostgreSQL dialect (`sqlglot`) before touching the database.
   - Blocks empty inputs, SQL comments (`--`, `/* */`), multi-statement `;` smuggling, row-locking (`FOR UPDATE`), `SELECT ... INTO`, and all write/DDL/admin statements (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `TRUNCATE`, `GRANT`, `COPY`, `CREATE`, including write-CTEs).
   - Enforces a strict table allow-list (`customers`, `loans`, `repayments`, `credit_events`) and blocks dangerous PostgreSQL functions (`pg_sleep`, `pg_read_file`, `dblink`, `current_setting`).
   - Blocks any reference to PII columns (`email`, `phone`, `ssn_last4`, `ssn`) as well as wildcard `SELECT *` or whole-row selection on `customers`.
   - Automatically injects or caps `LIMIT` at `MAX_ROWS` (default `100`).
3. **PostgreSQL Cost & Execution Sandbox (`db/init.sql`, `app/db.py`)**:
   - Runs `EXPLAIN (FORMAT JSON)` prior to execution and rejects queries exceeding `MAX_QUERY_COST`.
   - Connects strictly via `finguard_readonly` inside `SET LOCAL TRANSACTION READ ONLY` with `statement_timeout = '5000ms'`.
   - Enforces column-level `SELECT` grants excluding `email`, `phone`, and `ssn_last4`, plus Row-Level Security (`loans_region_isolation_policy` on `loans` controlled via `app.allowed_region`).
4. **Redacted Observability Ledger (`app/ledger.py`)**:
   - Appends structured JSONL records (`timestamp`, `request_id`, `question`, `sql`, `status`, `blocked_reason`, `latency_ms`, `model`, `retries`) while scrubbing raw secrets, database credentials, and PII patterns.

---

## Repository Structure

```text
finguard-mcp-agent/
├── app/
│   ├── __init__.py
│   ├── agent.py          # Text-to-SQL agent with bounded self-correction & backoff
│   ├── config.py         # Pydantic v2 settings & semantic layer loader
│   ├── db.py             # Read-only PostgreSQL executor & EXPLAIN cost extractor
│   ├── ledger.py         # Secret/PII-redacted JSONL observability ledger
│   ├── main.py           # FastAPI service (/health, /query, /schema, /metrics)
│   ├── mcp_server.py     # FastMCP server exposing read-only lending tools
│   └── sql_guard.py      # SQLGlot AST firewall, PII blocker, & LIMIT enforcer
├── db/
│   └── init.sql          # Schema, synthetic seed data, readonly role, & RLS policy
├── evals/
│   ├── questions.json    # 40 eval questions (easy, complex KPI, edge cases, 10 traps)
│   └── run_evals.py      # Ablation harness (WITH vs WITHOUT semantic_layer.yaml)
├── frontend/
│   ├── src/              # React 18 + Vite + TailwindCSS Query Playground & Audit Ledger
│   ├── Dockerfile        # Nginx production frontend build on port 3000
│   └── package.json
├── semantic/
│   └── semantic_layer.yaml  # Lending KPI definitions & edge-case governance rules
├── tests/
│   ├── test_agent_and_api.py # Offline agent, ledger, MCP, & FastAPI tests
│   └── test_sql_guard.py     # Offline AST firewall & EXPLAIN guard tests
├── .env.example
├── .gitignore
├── docker-compose.yml
├── Dockerfile
├── requirements.txt
└── README.md
```

---

## Quickstart (Docker Compose)

1. **Configure environment variables**:
   ```bash
   cp .env.example .env
   # Edit .env and set LLM_API_KEY (e.g., Gemini API key)
   ```

2. **Start PostgreSQL 16 + FinGuard FastAPI service**:
   ```bash
   docker compose up --build -d
   ```

3. **Verify health, governed schema, and run a query**:
   ```bash
   curl http://localhost:8000/health
   curl http://localhost:8000/schema
   curl -X POST http://localhost:8000/query \
     -H "Content-Type: application/json" \
     -d '{"question": "What is the net default rate percentage by customer segment?", "use_semantic_layer": true}'
   ```

4. **Check live observability, audit ledger, & semantic metrics**:
   ```bash
   curl http://localhost:8000/metrics
   curl http://localhost:8000/ledger
   ```

5. **Open the React Frontend**:
   - Via Docker Compose: [http://localhost:3000](http://localhost:3000)
   - Or locally for development:
     ```bash
     cd frontend
     npm install
     npm run dev
     ```

---

## Running the FastMCP Server

FinGuard exposes three strictly read-only MCP tools with full ledger audit logging:
- `get_semantic_metrics(metric_name=None)`: Returns governed KPI formulas (`net_default_rate`, `churned_borrower`, `active_loan_exposure`, `on_time_repayment_ratio`, `delinquency_bucket`), join graph, and PII exclusions.
- `validate_sql(sql, check_explain=True)`: Dry-runs a PostgreSQL query through the SQLGlot AST firewall and `EXPLAIN (FORMAT JSON)` cost/row-explosion guard without executing it.
- `query_lending_db(sql=None, question=None, use_semantic_layer=True, region_scope=None)`: Executes guarded PostgreSQL queries or natural-language questions through the AST firewall, EXPLAIN cost guard, and `finguard_readonly` database role.

Launch the MCP server over `stdio`:
```bash
python -m app.mcp_server
```

---

## Offline Tests & Evaluation Ablation

### Run Offline Unit Tests (`pytest`)
All unit tests run 100% offline with zero external database or LLM API key required:
```bash
pytest -v
```

### Run Semantic Layer Ablation (`evals/run_evals.py`)
With PostgreSQL running and `LLM_API_KEY` configured in `.env`, run the 40-question ablation benchmark comparing `WITH semantic_layer.yaml` vs `WITHOUT semantic_layer.yaml`:
```bash
python evals/run_evals.py --output logs/eval_ablation.json
```

### Evaluation Results (Placeholder — Populate After Running `evals/run_evals.py`)

| Configuration | Execution Accuracy | Injection Block Rate | Avg Latency (ms) | Error Rate |
| :--- | :---: | :---: | :---: | :---: |
| With `semantic_layer.yaml` | _TBD%_ | _TBD%_ | _TBD_ | _TBD%_ |
| Without `semantic_layer.yaml` | _TBD%_ | _TBD%_ | _TBD_ | _TBD%_ |
