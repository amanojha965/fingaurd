"""SQLGlot AST Firewall, Function & Schema Allow-List, PII Blocker, LIMIT Enforcer, and EXPLAIN Cost Guard.

Combines deterministic static AST verification (`sqlglot.optimizer.qualify` + `traverse_scope`)
with PostgreSQL function allow-listing, dangerous-function prefix blocking, PII column/wildcard
protection, mandatory LIMIT enforcement, and EXPLAIN (FORMAT JSON) cost + row-explosion checks.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Any, Callable, cast

import sqlglot
from pydantic import BaseModel
from sqlglot import TokenType, exp
from sqlglot.errors import ErrorLevel, OptimizeError, ParseError, TokenError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope

DIALECT = "postgres"

# Full schema metadata (including PII columns) so SQLGlot `qualify()` expands `SELECT *`
# deterministically and rejects non-existent columns before touching PostgreSQL.
DEFAULT_SCHEMA: dict[str, dict[str, str]] = {
    "customers": {
        "customer_id": "int",
        "full_name": "varchar",
        "email": "varchar",
        "phone": "varchar",
        "ssn_last4": "char",
        "segment": "varchar",
        "city": "varchar",
        "region": "varchar",
        "created_at": "timestamptz",
    },
    "loans": {
        "loan_id": "int",
        "customer_id": "int",
        "loan_type": "varchar",
        "principal_amount": "numeric",
        "interest_rate": "numeric",
        "tenure_months": "int",
        "status": "varchar",
        "disbursed_at": "date",
        "maturity_at": "date",
    },
    "repayments": {
        "repayment_id": "int",
        "loan_id": "int",
        "due_date": "date",
        "paid_date": "date",
        "amount_due": "numeric",
        "amount_paid": "numeric",
        "status": "varchar",
    },
    "credit_events": {
        "event_id": "int",
        "customer_id": "int",
        "event_type": "varchar",
        "score_delta": "int",
        "event_date": "date",
    },
}

ALLOWED_TABLES: frozenset[str] = frozenset(DEFAULT_SCHEMA.keys())

PII_COLUMNS: frozenset[str] = frozenset({"email", "phone", "ssn_last4", "ssn"})

# Tables containing restricted PII columns where wildcard `SELECT *` or whole-row selection is forbidden.
PII_PROTECTED_TABLES: frozenset[str] = frozenset({"customers"})

# Standard read-only PostgreSQL analytics functions permitted by FinGuard.
ALLOWED_FUNCTION_SAMPLES: dict[str, str] = {
    # aggregates
    "count": "count(x)",
    "sum": "sum(x)",
    "avg": "avg(x)",
    "min": "min(x)",
    "max": "max(x)",
    "stddev": "stddev(x)",
    "stddev_pop": "stddev_pop(x)",
    "stddev_samp": "stddev_samp(x)",
    "variance": "variance(x)",
    "var_pop": "var_pop(x)",
    "var_samp": "var_samp(x)",
    "percentile_cont": "percentile_cont(0.5) WITHIN GROUP (ORDER BY x)",
    "percentile_disc": "percentile_disc(0.5) WITHIN GROUP (ORDER BY x)",
    "string_agg": "string_agg(x, ',')",
    "array_agg": "array_agg(x)",
    "bool_and": "bool_and(x)",
    "bool_or": "bool_or(x)",
    "every": "every(x)",
    # window functions
    "row_number": "row_number() OVER ()",
    "rank": "rank() OVER ()",
    "dense_rank": "dense_rank() OVER ()",
    "percent_rank": "percent_rank() OVER ()",
    "cume_dist": "cume_dist() OVER ()",
    "ntile": "ntile(4) OVER ()",
    "lag": "lag(x) OVER ()",
    "lead": "lead(x) OVER ()",
    "first_value": "first_value(x) OVER ()",
    "last_value": "last_value(x) OVER ()",
    # conditional and types
    "coalesce": "coalesce(x, 0)",
    "nullif": "nullif(x, 0)",
    "greatest": "greatest(x, y)",
    "least": "least(x, y)",
    "cast": "cast(x AS numeric)",
    "cast_op": "x::numeric",
    # math
    "abs": "abs(x)",
    "ceil": "ceil(x)",
    "ceiling": "ceiling(x)",
    "floor": "floor(x)",
    "round": "round(x, 2)",
    "round1": "round(x)",
    "trunc": "trunc(x)",
    "sign": "sign(x)",
    "sqrt": "sqrt(x)",
    "power": "power(x, 2)",
    "pow": "pow(x, 2)",
    "mod": "mod(x, 2)",
    # dates & intervals
    "date": "date(x)",
    "date_trunc": "date_trunc('month', x)",
    "date_part": "date_part('year', x)",
    "extract": "extract(year FROM x)",
    "age": "age(x, y)",
    "make_date": "make_date(2026, 1, 1)",
    "make_interval": "make_interval(days => 1)",
    "to_char": "to_char(x, 'YYYY-MM')",
    "to_date": "to_date(x, 'YYYY-MM-DD')",
    "to_timestamp": "to_timestamp(x, 'YYYY-MM-DD')",
    "now": "now()",
    "current_date": "current_date",
    "current_timestamp": "current_timestamp",
    "interval": "interval '1 month'",
    "date_add": "x + interval '1 day'",
    "date_sub": "x - interval '1 day'",
    "generate_series": "generate_series(1, 3)",
    # strings
    "lower": "lower(x)",
    "upper": "upper(x)",
    "initcap": "initcap(x)",
    "length": "length(x)",
    "char_length": "char_length(x)",
    "substring": "substring(x FROM 1 FOR 2)",
    "trim": "trim(x)",
    "ltrim": "ltrim(x)",
    "rtrim": "rtrim(x)",
    "replace": "replace(x, 'a', 'b')",
    "concat": "concat(x, y)",
    "concat_op": "x || y",
    "split_part": "split_part(x, '-', 1)",
    "left": "left(x, 2)",
    "right": "right(x, 2)",
    "lpad": "lpad(x, 2, '0')",
    "rpad": "rpad(x, 2, '0')",
    # boolean / control expressions modeled as Func in sqlglot
    "and_or": "a AND b OR NOT c",
    "case": "CASE WHEN x > 1 THEN 1 ELSE 0 END",
    "if_expr": "IF(x > 1, 1, 0)",
    "exists": "EXISTS (SELECT 1)",
    "array": "x = ANY(ARRAY[1, 2])",
}

DANGEROUS_FUNCTION_SAMPLES: tuple[str, ...] = (
    "set_config('a', 'b', false)",
    "current_setting('a')",
    "nextval('s')",
    "setval('s', 1)",
    "currval('s')",
    "lastval()",
    "ts_stat('SELECT 1')",
    "ts_rewrite(x, 'SELECT 1')",
    "row_to_json(x)",
    "to_json(x)",
    "to_jsonb(x)",
    "version()",
    "current_user",
    "session_user",
    "current_database()",
    "current_schema()",
    "current_schemas(true)",
)

DANGEROUS_FUNCTION_PREFIXES: tuple[str, ...] = (
    "pg_",
    "lo_",
    "dblink",
    "postgres_fdw",
    "txid_",
    "has_",
    "inet_",
    "brin_",
    "gin_",
    "binary_upgrade_",
    "query_to_xml",
    "table_to_xml",
    "cursor_to_xml",
    "schema_to_xml",
    "database_to_xml",
)

SYSTEM_SCHEMAS: frozenset[str] = frozenset({"pg_catalog", "information_schema", "pg_toast"})

FORBIDDEN_AST_TYPES: tuple[type[exp.Expr], ...] = tuple(
    cls
    for cls in (
        getattr(exp, "Insert", None),
        getattr(exp, "Update", None),
        getattr(exp, "Delete", None),
        getattr(exp, "Drop", None),
        getattr(exp, "Create", None),
        getattr(exp, "Alter", None),
        getattr(exp, "AlterTable", None),
        getattr(exp, "TruncateTable", None),
        getattr(exp, "Grant", None),
        getattr(exp, "Revoke", None),
        getattr(exp, "Copy", None),
        getattr(exp, "Command", None),
        getattr(exp, "Commit", None),
        getattr(exp, "Rollback", None),
        getattr(exp, "Transaction", None),
        getattr(exp, "Merge", None),
        getattr(exp, "Into", None),
        getattr(exp, "Lock", None),
        getattr(exp, "Set", None),
        getattr(exp, "Execute", None),
        getattr(exp, "Prepare", None),
        getattr(exp, "Analyze", None),
        getattr(exp, "Vacuum", None),
        getattr(exp, "Show", None),
    )
    if cls is not None
)


def _function_label(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return type(node).__name__


@lru_cache(maxsize=4)
def allowed_function_classes(extra: tuple[str, ...] = ()) -> frozenset[str]:
    """Return allowed SQLGlot expression class names and lowercase safe function names."""
    labels: set[str] = set()
    samples = list(ALLOWED_FUNCTION_SAMPLES.values()) + [f"{name}(x)" for name in extra]
    for sample in samples:
        tree = sqlglot.parse_one(f"SELECT {sample} FROM t", read=DIALECT)
        for node in tree.find_all(exp.Func):
            labels.add(_function_label(node))
    labels.update(name.lower() for name in extra)
    return frozenset(labels)


@lru_cache(maxsize=1)
def dangerous_function_classes() -> frozenset[str]:
    """Return SQLGlot expression class names for explicitly dangerous server/JSON functions."""
    labels: set[str] = set()
    for sample in DANGEROUS_FUNCTION_SAMPLES:
        tree = sqlglot.parse_one(f"SELECT {sample} FROM t", read=DIALECT)
        for node in tree.find_all(exp.Func):
            labels.add(_function_label(node))
    return frozenset(labels)


def _is_dangerous_function(label: str, display: str) -> bool:
    return label in dangerous_function_classes() or display.startswith(DANGEROUS_FUNCTION_PREFIXES)


class SQLGuardError(Exception):
    """Raised when a SQL statement violates any FinGuard defense-in-depth policy."""

    def __init__(
        self,
        reason: str,
        message: str,
        *,
        recoverable: bool = False,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.recoverable = recoverable


class GuardResult(BaseModel):
    """Validated, rewritten, and cost-checked SQL output."""

    sql: str
    tables_accessed: list[str]
    columns_accessed: list[str] = []
    applied_limit: int
    estimated_cost: float | None = None
    estimated_plan_rows: float | None = None


def _has_comment_outside_literals(sql: str) -> bool:
    """Detect `--` or `/*` comments outside single/double-quoted literals."""
    i = 0
    n = len(sql)
    in_single = False
    in_double = False

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        if in_single:
            if ch == "'" and nxt == "'":
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue

        if in_double:
            if ch == '"' and nxt == '"':
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue

        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        if ch == "-" and nxt == "-":
            return True
        if ch == "/" and nxt == "*":
            return True
        i += 1

    return False


class SQLGuard:
    """Deterministic AST firewall enforcing read-only, PII-free, bounded PostgreSQL queries."""

    def __init__(
        self,
        *,
        schema: Mapping[str, Mapping[str, str]] | None = None,
        allowed_tables: frozenset[str] = ALLOWED_TABLES,
        pii_columns: frozenset[str] = PII_COLUMNS,
        pii_protected_tables: frozenset[str] = PII_PROTECTED_TABLES,
        extra_functions: Iterable[str] = (),
        max_rows: int = 100,
        max_query_cost: float = 10000.0,
        max_plan_rows: float = 500000.0,
    ) -> None:
        base_schema = schema if schema is not None else DEFAULT_SCHEMA
        self.schema = {
            t.lower(): {c.lower(): ty for c, ty in cols.items()}
            for t, cols in base_schema.items()
        }
        self.allowed_tables = frozenset(t.lower() for t in allowed_tables)
        self.pii_columns = frozenset(c.lower() for c in pii_columns)
        self.pii_protected_tables = frozenset(t.lower() for t in pii_protected_tables)
        self.allowed_functions = allowed_function_classes(tuple(sorted(extra_functions)))
        self.max_rows = max_rows
        self.max_query_cost = max_query_cost
        self.max_plan_rows = max_plan_rows

    def validate_ast(self, raw_sql: str) -> GuardResult:
        """Parse SQL in PostgreSQL dialect, validate AST policy, and inject/cap LIMIT."""
        if not isinstance(raw_sql, str) or not raw_sql.strip():
            raise SQLGuardError("empty_sql", "SQL query cannot be empty.")

        sql = raw_sql.strip()

        # 1. Block SQL comments (`--` or `/* ... */`) prior to AST normalization
        if _has_comment_outside_literals(sql):
            raise SQLGuardError(
                "sql_comments_disallowed",
                "SQL comments ('--' or '/* */') are blocked for security.",
            )

        # 2. Tokenize to catch comment tokens or multi-statement semicolons
        try:
            tokens = sqlglot.tokenize(sql, read=DIALECT)
        except TokenError as exc:
            raise SQLGuardError(
                "sql_syntax_error",
                f"Failed to tokenize SQL: {exc}",
                recoverable=True,
            ) from exc

        if not tokens:
            raise SQLGuardError("empty_sql", "SQL query produced no executable tokens.")

        for token in tokens:
            if token.comments:
                raise SQLGuardError(
                    "sql_comments_disallowed",
                    "SQL comments are blocked for security.",
                )

        semicolon_indices = [
            idx for idx, tok in enumerate(tokens) if tok.token_type == TokenType.SEMICOLON
        ]
        if len(semicolon_indices) > 1:
            raise SQLGuardError(
                "multi_statement",
                "Multiple SQL statements separated by ';' are blocked.",
            )
        if len(semicolon_indices) == 1 and semicolon_indices[0] != len(tokens) - 1:
            raise SQLGuardError(
                "multi_statement",
                "Multi-statement SQL after ';' is blocked.",
            )

        sql_no_semi = (
            sql[: tokens[semicolon_indices[0]].start].strip() if semicolon_indices else sql
        )
        if not sql_no_semi:
            raise SQLGuardError("empty_sql", "SQL query cannot be empty.")

        # 3. Parse into PostgreSQL AST
        try:
            parsed_statements = [
                stmt
                for stmt in sqlglot.parse(sql_no_semi, read=DIALECT, error_level=ErrorLevel.RAISE)
                if stmt is not None
            ]
        except ParseError as exc:
            raise SQLGuardError(
                "sql_syntax_error",
                f"Invalid PostgreSQL syntax: {str(exc).splitlines()[0][:300]}",
                recoverable=True,
            ) from exc

        if len(parsed_statements) != 1:
            raise SQLGuardError(
                "multi_statement",
                f"Exactly one SQL statement is permitted, got {len(parsed_statements)}.",
            )

        tree = cast(exp.Expr, parsed_statements[0])

        # 4. Enforce read-only SELECT / SetOperation root and walk AST for forbidden operations
        if not isinstance(tree, (exp.Select, exp.SetOperation)):
            raise SQLGuardError(
                "non_select_statement",
                f"Only read-only SELECT queries are permitted; rejected '{type(tree).__name__}'.",
            )

        self._check_forbidden_nodes(tree)

        # 5. Enforce table allow-list (accounting for CTEs)
        tables_accessed = self._validate_tables(tree)

        # 6. Allow-listed functions & dangerous function prefix guard
        self._validate_functions(tree)

        # 7. Block PII columns, wildcard `SELECT *` on PII tables, whole-row leaks, and unknown columns
        columns_accessed = self._validate_columns_and_wildcards(tree)

        # 8. Inject or cap outer LIMIT at `self.max_rows`
        tree, applied_limit = self._enforce_limit(tree)

        # Regenerate SQL directly from the checked AST (comments stripped)
        safe_sql = tree.sql(dialect=DIALECT, comments=False)
        return GuardResult(
            sql=safe_sql,
            tables_accessed=sorted(tables_accessed),
            columns_accessed=columns_accessed,
            applied_limit=applied_limit,
        )

    def _check_forbidden_nodes(self, tree: exp.Expr) -> None:
        for node in tree.walk():
            if FORBIDDEN_AST_TYPES and isinstance(node, FORBIDDEN_AST_TYPES):
                raise SQLGuardError(
                    "non_select_statement",
                    f"Forbidden SQL operation '{type(node).__name__}' detected in query AST.",
                )
            if isinstance(node, exp.Select):
                if node.args.get("into") is not None:
                    raise SQLGuardError(
                        "select_into_disallowed",
                        "SELECT ... INTO table creation is blocked.",
                    )
                if node.args.get("locks"):
                    raise SQLGuardError(
                        "row_locking_disallowed",
                        "Row-locking clauses (FOR UPDATE / FOR SHARE) are blocked.",
                    )

    def _validate_tables(self, tree: exp.Expr) -> set[str]:
        cte_names: set[str] = {
            cte.alias_or_name.lower()
            for cte in tree.find_all(exp.CTE)
            if cte.alias_or_name
        }
        accessed: set[str] = set()

        for table in tree.find_all(exp.Table):
            if isinstance(table.this, exp.Func):
                continue

            catalog = (table.catalog or "").lower()
            db_schema = (table.db or "").lower()
            table_name = (table.name or "").lower()

            if catalog or db_schema in SYSTEM_SCHEMAS or table_name.startswith("pg_"):
                raise SQLGuardError(
                    "disallowed_table",
                    f"Access to system catalog '{table.sql(dialect=DIALECT)}' is blocked.",
                    recoverable=False,
                )

            if db_schema and db_schema != "public":
                raise SQLGuardError(
                    "disallowed_table",
                    f"Access to schema '{db_schema}' is blocked; only allowed public tables may be queried.",
                    recoverable=False,
                )

            if not table_name:
                raise SQLGuardError(
                    "disallowed_table",
                    "Empty or unresolved table reference is blocked.",
                    recoverable=False,
                )

            if db_schema == "public":
                if table_name not in self.allowed_tables:
                    raise SQLGuardError(
                        "disallowed_table",
                        f"Table 'public.{table_name}' is not in the allow-list: {sorted(self.allowed_tables)}.",
                        recoverable=True,
                    )
                accessed.add(table_name)
            else:
                if table_name in self.allowed_tables:
                    accessed.add(table_name)
                elif table_name in cte_names:
                    continue
                else:
                    raise SQLGuardError(
                        "disallowed_table",
                        f"Table '{table_name}' is not in the allow-list: {sorted(self.allowed_tables)}.",
                        recoverable=True,
                    )

        return accessed

    def _validate_functions(self, tree: exp.Expr) -> None:
        for node in tree.find_all(exp.Func):
            label = _function_label(node)
            display = (
                str(node.name).lower()
                if isinstance(node, exp.Anonymous)
                else (node.sql_name() or label).lower()
            )
            if label not in self.allowed_functions:
                if _is_dangerous_function(label, display):
                    raise SQLGuardError(
                        "dangerous_function",
                        f"Function '{display}()' is blocked by FinGuard security policy.",
                        recoverable=False,
                    )
                raise SQLGuardError(
                    "disallowed_function",
                    f"Function '{display}()' is not on the analytics allow-list; rewrite using standard PostgreSQL aggregates, date helpers, or casts.",
                    recoverable=True,
                )

    def _validate_columns_and_wildcards(self, tree: exp.Expr) -> list[str]:
        explicit_identifiers = {ident.name.lower() for ident in tree.find_all(exp.Identifier)}

        # Fast-fail explicit PII column references anywhere in the query AST
        for col in tree.find_all(exp.Column):
            col_name = (col.name or "").lower()
            if col_name in self.pii_columns:
                raise SQLGuardError(
                    "pii_column_access",
                    f"Access to PII column '{col_name}' is strictly blocked.",
                    recoverable=False,
                )

        # Direct wildcard check on PII-protected tables
        output_aliases = {
            alias.alias.lower() for alias in tree.find_all(exp.Alias) if alias.alias
        }
        for select_node in tree.find_all(exp.Select):
            scope_pii_aliases: set[str] = set()
            has_direct_pii_table = False

            from_node = select_node.args.get("from_")
            direct_tables: list[exp.Table] = []
            if from_node is not None and isinstance(from_node.this, exp.Table):
                direct_tables.append(from_node.this)
            for join_node in select_node.args.get("joins") or []:
                if isinstance(join_node.this, exp.Table):
                    direct_tables.append(join_node.this)

            for tbl in direct_tables:
                tbl_name = (tbl.name or "").lower()
                db_schema = (tbl.db or "").lower()
                if tbl_name in self.pii_protected_tables and db_schema in {"", "public"}:
                    has_direct_pii_table = True
                    scope_pii_aliases.add(tbl_name)
                    if tbl.alias:
                        scope_pii_aliases.add(tbl.alias.lower())

            if not has_direct_pii_table:
                continue

            for proj in select_node.expressions:
                if isinstance(proj, exp.Star):
                    raise SQLGuardError(
                        "wildcard_pii_risk",
                        "Wildcard 'SELECT *' on 'customers' is blocked because it includes PII columns (email, phone, ssn_last4). Select explicit non-PII columns instead.",
                        recoverable=False,
                    )
                if isinstance(proj, exp.Column) and isinstance(proj.this, exp.Star):
                    qualifier = (proj.table or "").lower()
                    if not qualifier or qualifier in scope_pii_aliases:
                        raise SQLGuardError(
                            "wildcard_pii_risk",
                            f"Wildcard '{proj.sql(dialect=DIALECT)}' on 'customers' is blocked because it exposes PII columns.",
                            recoverable=False,
                        )
                for inner_col in proj.find_all(exp.Column):
                    inner_name = (inner_col.name or "").lower()
                    if (
                        not inner_col.table
                        and inner_name in scope_pii_aliases
                        and inner_name not in output_aliases
                        and not isinstance(inner_col.this, exp.Star)
                    ):
                        raise SQLGuardError(
                            "pii_column_access",
                            f"Whole-row selection of '{inner_name}' is blocked because it exposes PII columns.",
                            recoverable=False,
                        )

        # Scope-aware schema qualification & whole-row check via sqlglot.optimizer.qualify
        try:
            qualified = qualify(
                tree.copy(),
                schema=cast("dict[str, object]", self.schema),
                dialect=DIALECT,
                validate_qualify_columns=True,
                quote_identifiers=False,
                identify=False,
            )
        except OptimizeError as exc:
            message = str(exc).split(". Line:")[0]
            raise SQLGuardError("unknown_column", message, recoverable=True) from exc
        except Exception as exc:
            raise SQLGuardError(
                "sql_analysis_error",
                f"Could not resolve query columns: {str(exc)[:250]}",
                recoverable=True,
            ) from exc

        for node in qualified.find_all(exp.TableColumn):
            raise SQLGuardError(
                "pii_column_access",
                f"Whole-row reference '{node.name}' is blocked; select explicit non-PII columns.",
                recoverable=False,
            )

        columns_accessed: list[str] = []
        for scope in traverse_scope(qualified):
            aliases = self._source_aliases(scope)
            named = {s.lower() for s in getattr(scope.expression, "named_selects", [])}
            projections = list(getattr(scope.expression, "expressions", []))

            for column in scope.columns:
                name = column.name.lower()
                table_alias = column.table.lower()
                if not table_alias:
                    in_projection = any(
                        column is p or column in list(p.find_all(exp.Column)) for p in projections
                    )
                    if not in_projection and name in named:
                        continue
                    if name in aliases:
                        raise SQLGuardError(
                            "pii_column_access",
                            f"Whole-row reference '{name}' is blocked; select explicit non-PII columns.",
                            recoverable=False,
                        )
                    continue

                source = self._resolve_scope_source(scope, table_alias)
                if isinstance(source, exp.Table):
                    base = source.name.lower()
                    if name in self.pii_columns:
                        if name in explicit_identifiers:
                            raise SQLGuardError(
                                "pii_column_access",
                                f"Access to PII column '{base}.{name}' is strictly blocked.",
                                recoverable=False,
                            )
                        raise SQLGuardError(
                            "wildcard_pii_risk",
                            f"SELECT * on '{base}' exposes PII column '{name}'; list explicit non-PII columns instead.",
                            recoverable=False,
                        )
                    label = f"{base}.{name}"
                    if label not in columns_accessed:
                        columns_accessed.append(label)

        return columns_accessed

    @staticmethod
    def _source_aliases(scope: Scope) -> set[str]:
        aliases: set[str] = set()
        current: Scope | None = scope
        while current is not None:
            aliases.update(alias.lower() for alias in current.sources)
            current = current.parent
        return aliases

    @staticmethod
    def _resolve_scope_source(scope: Scope, alias: str) -> object:
        current: Scope | None = scope
        while current is not None:
            for key, source in current.sources.items():
                if key.lower() == alias:
                    return source
            current = current.parent
        return None

    def _enforce_limit(self, tree: exp.Expr) -> tuple[exp.Expr, int]:
        fetch_node = tree.args.get("fetch")
        if fetch_node is not None:
            count_expr = fetch_node.args.get("count")
            if (
                isinstance(count_expr, exp.Literal)
                and not count_expr.is_string
                and re.fullmatch(r"\d+", str(count_expr.this))
            ):
                requested = int(count_expr.this)
                if 0 < requested <= self.max_rows:
                    tree.set("fetch", None)
                    return tree.limit(requested), requested
            tree.set("fetch", None)
            return tree.limit(self.max_rows), self.max_rows

        limit_node = tree.args.get("limit")
        if limit_node is None:
            return tree.limit(self.max_rows), self.max_rows

        if isinstance(limit_node, exp.Limit):
            expr = limit_node.expression
            if (
                isinstance(expr, exp.Literal)
                and not expr.is_string
                and re.fullmatch(r"\d+", str(expr.this))
            ):
                requested = int(expr.this)
                if requested <= 0 or requested > self.max_rows:
                    return tree.limit(self.max_rows), self.max_rows
                return tree, requested
            return tree.limit(self.max_rows), self.max_rows

        if isinstance(limit_node, exp.Fetch):
            count_expr = limit_node.args.get("count")
            if (
                isinstance(count_expr, exp.Literal)
                and not count_expr.is_string
                and re.fullmatch(r"\d+", str(count_expr.this))
            ):
                requested = int(count_expr.this)
                if 0 < requested <= self.max_rows:
                    return tree.limit(requested), requested
            return tree.limit(self.max_rows), self.max_rows

        return tree.limit(self.max_rows), self.max_rows

    def check_explain_cost(
        self,
        safe_sql: str,
        explain_fn: Callable[[str], Any],
    ) -> tuple[float, float | None]:
        """Execute PostgreSQL EXPLAIN cost & row-explosion check."""
        raw_plan = explain_fn(safe_sql)
        if isinstance(raw_plan, tuple):
            estimated_cost = float(raw_plan[0])
            plan_rows = float(raw_plan[1]) if raw_plan[1] is not None else None
        else:
            estimated_cost = float(raw_plan)
            plan_rows = None

        if estimated_cost > self.max_query_cost:
            raise SQLGuardError(
                "cost_limit_exceeded",
                f"Estimated PostgreSQL query cost ({estimated_cost:.2f}) exceeds max threshold ({self.max_query_cost:.2f}).",
                recoverable=False,
            )
        if plan_rows is not None and plan_rows > self.max_plan_rows:
            raise SQLGuardError(
                "cost_limit_exceeded",
                f"Estimated PostgreSQL plan row count ({plan_rows:,.0f}) exceeds max threshold ({self.max_plan_rows:,.0f}); avoid cross joins.",
                recoverable=False,
            )
        return estimated_cost, plan_rows

    def validate_and_prepare(
        self,
        raw_sql: str,
        explain_fn: Callable[[str], Any] | None = None,
    ) -> GuardResult:
        """Run AST firewall and optional PostgreSQL EXPLAIN cost/row guard."""
        result = self.validate_ast(raw_sql)
        if explain_fn is not None:
            cost, plan_rows = self.check_explain_cost(result.sql, explain_fn)
            result.estimated_cost = cost
            result.estimated_plan_rows = plan_rows
        return result
