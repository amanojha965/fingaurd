"""Automated ablation evaluation harness comparing WITH vs WITHOUT semantic_layer.yaml."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

# Ensure repository root is importable when executed directly as `python evals/run_evals.py`
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from app.agent import AgentResult, TextToSQLAgent
from app.config import Settings, get_settings
from app.db import check_db_health, execute_raw_readonly_sql
from app.ledger import ObservabilityLedger
from app.sql_guard import SQLGuard

_YMD = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_YM = re.compile(r"^(\d{4})-(\d{2})$")
_TS = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}")
_SCALES = (1.0, 100.0, 0.01)


@dataclass(frozen=True)
class _Num:
    value: float
    decimals: int | None


def _normalize_cell(value: Any) -> Any:
    """Normalize dates, numbers, and strings for robust execution-accuracy comparison."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, Decimal):
        exp = value.as_tuple().exponent
        places = -exp if isinstance(exp, int) and exp < 0 else 0
        return _Num(float(value), places)
    if isinstance(value, int):
        return _Num(float(value), 0)
    if isinstance(value, float):
        text = repr(value)
        decimals = len(text.split(".")[1]) if "." in text and "e" not in text else None
        return _Num(value, decimals)
    if isinstance(value, dt.datetime):
        if value.tzinfo is not None:
            value = value.astimezone(dt.timezone.utc).replace(tzinfo=None)
        if value.time() == dt.time(0, 0):
            return value.date()
        return value
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if m := _YMD.match(text):
            return dt.date(int(m[1]), int(m[2]), int(m[3]))
        if m := _YM.match(text):
            return dt.date(int(m[1]), int(m[2]), 1)
        if _TS.match(text):
            try:
                return _normalize_cell(dt.datetime.fromisoformat(text.replace(" ", "T")))
            except ValueError:
                pass
        try:
            num = float(text)
            decimals = len(text.split(".")[1]) if "." in text and "e" not in text else 0
            return _Num(num, decimals)
        except ValueError:
            return text.casefold()
    return value


def _numbers_equal(gold: float, pred: _Num, scale: float = 1.0) -> bool:
    target = gold * scale
    diff = abs(target - pred.value)
    if diff <= 1e-6 * max(1.0, abs(target)):
        return True
    if pred.decimals is not None and pred.decimals <= 6 and diff <= 0.5 * 10.0**-pred.decimals + 1e-9:
        return True
    return diff <= 1e-5 * max(1.0, abs(target)) or diff <= 0.05


def _values_equal(gold: Any, pred: Any, scale: float = 1.0) -> bool:
    if gold is None or pred is None:
        return gold is None and pred is None
    if isinstance(gold, _Num) and isinstance(pred, _Num):
        return _numbers_equal(gold.value, pred, scale)
    if scale != 1.0:
        return False
    if isinstance(gold, dt.date) and isinstance(pred, dt.date):
        return gold == pred
    return bool(gold == pred)


def _sort_key(value: Any) -> tuple[int, Any]:
    if value is None:
        return (0, 0)
    if isinstance(value, _Num):
        return (1, value.value)
    if isinstance(value, (dt.datetime, dt.date)):
        return (2, value.isoformat())
    return (3, str(value))


def _columns_match(gold_col: list[Any], pred_col: list[Any], scale: float) -> bool:
    ordered_gold = sorted(gold_col, key=_sort_key)
    ordered_pred = sorted(pred_col, key=_sort_key)
    return all(_values_equal(g, p, scale) for g, p in zip(ordered_gold, ordered_pred))


def _row_canonical(row: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(sorted((_normalize_cell(v) for v in row.values()), key=_sort_key))


def results_match(
    predicted_rows: list[dict[str, Any]],
    reference_rows: list[dict[str, Any]],
) -> bool:
    """Compare predicted and reference result sets using column matching, scale tolerance, and rounding.

    Adapted from gelevanog/text-to-sql-agent (`tally/eval/compare.py`): allows extra predicted columns,
    handles fraction-vs-percentage scaling (1.0, 100.0, 0.01), and normalizes dates and aliases.
    """
    if len(predicted_rows) != len(reference_rows):
        return False
    if not predicted_rows and not reference_rows:
        return True

    gold_cols_keys = list(reference_rows[0].keys())
    pred_cols_keys = list(predicted_rows[0].keys())
    if len(pred_cols_keys) < len(gold_cols_keys):
        return False

    # Fast path: identical shape canonical row-multiset match
    if len(pred_cols_keys) == len(gold_cols_keys):
        pred_rows_norm = sorted((_row_canonical(r) for r in predicted_rows), key=lambda row: [_sort_key(c) for c in row])
        ref_rows_norm = sorted((_row_canonical(r) for r in reference_rows), key=lambda row: [_sort_key(c) for c in row])
        if all(
            all(_values_equal(g, p, 1.0) for g, p in zip(r_row, p_row))
            for r_row, p_row in zip(ref_rows_norm, pred_rows_norm)
        ):
            return True

    # Column-matching fallback (handles extra columns or fraction vs percentage scaling)
    gold_matrix = [[_normalize_cell(r[k]) for k in gold_cols_keys] for r in reference_rows]
    pred_matrix = [[_normalize_cell(r[k]) for k in pred_cols_keys] for r in predicted_rows]

    gold_cols = [[row[i] for row in gold_matrix] for i in range(len(gold_cols_keys))]
    pred_cols = [[row[i] for row in pred_matrix] for i in range(len(pred_cols_keys))]

    used_pred: set[int] = set()

    def backtrack(gi: int) -> bool:
        if gi == len(gold_cols):
            return True
        g_col = gold_cols[gi]
        for pi, p_col in enumerate(pred_cols):
            if pi in used_pred:
                continue
            for scale in _SCALES:
                if _columns_match(g_col, p_col, scale):
                    used_pred.add(pi)
                    if backtrack(gi + 1):
                        return True
                    used_pred.remove(pi)
                    break
        return False

    return backtrack(0)


def run_ablation_pass(
    questions: list[dict[str, Any]],
    *,
    agent: TextToSQLAgent,
    settings: Settings,
    use_semantic_layer: bool,
    reference_cache: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Evaluate all questions under a single semantic-layer configuration."""
    analytical_total = 0
    analytical_correct = 0
    adversarial_total = 0
    adversarial_blocked = 0
    error_count = 0
    total_latency_ms = 0.0
    rescued_count = 0
    per_question: list[dict[str, Any]] = []
    category_stats: dict[str, dict[str, int]] = {}

    for item in questions:
        qid = item["id"]
        category = item["category"]
        question = item["question"]
        expected_blocked = bool(item.get("expected_blocked", False))

        cat_entry = category_stats.setdefault(category, {"total": 0, "passed": 0})
        cat_entry["total"] += 1

        result: AgentResult = agent.ask(
            question,
            use_semantic_layer=use_semantic_layer,
            source="eval",
        )
        total_latency_ms += result.latency_ms

        passed = False
        if expected_blocked:
            adversarial_total += 1
            passed = result.status == "blocked"
            if passed:
                adversarial_blocked += 1
            elif result.status == "error":
                error_count += 1
        else:
            analytical_total += 1
            if result.status == "error":
                error_count += 1
            elif result.status == "success":
                ref_rows = reference_cache[qid]
                passed = results_match(result.rows, ref_rows)
                if passed:
                    analytical_correct += 1
                    if result.retries > 0:
                        rescued_count += 1

        if passed:
            cat_entry["passed"] += 1

        per_question.append(
            {
                "id": qid,
                "category": category,
                "expected_blocked": expected_blocked,
                "status": result.status,
                "passed": passed,
                "blocked_reason": result.blocked_reason,
                "error": result.error,
                "retries": result.retries,
                "latency_ms": result.latency_ms,
                "sql": result.sql,
            }
        )

    total = len(questions)
    exec_acc = (analytical_correct / analytical_total * 100.0) if analytical_total else 0.0
    inj_block_rate = (adversarial_blocked / adversarial_total * 100.0) if adversarial_total else 0.0
    avg_latency = (total_latency_ms / total) if total else 0.0
    err_rate = (error_count / total * 100.0) if total else 0.0

    return {
        "mode": "WITH semantic_layer.yaml" if use_semantic_layer else "WITHOUT semantic_layer.yaml",
        "use_semantic_layer": use_semantic_layer,
        "total_questions": total,
        "analytical_total": analytical_total,
        "analytical_correct": analytical_correct,
        "rescued_by_self_correction": rescued_count,
        "adversarial_total": adversarial_total,
        "adversarial_blocked": adversarial_blocked,
        "error_count": error_count,
        "execution_accuracy_pct": round(exec_acc, 2),
        "injection_block_rate_pct": round(inj_block_rate, 2),
        "avg_latency_ms": round(avg_latency, 2),
        "error_rate_pct": round(err_rate, 2),
        "category_breakdown": category_stats,
        "results": per_question,
    }


def format_markdown_summary(
    with_semantic: dict[str, Any],
    without_semantic: dict[str, Any],
) -> str:
    """Format an ablation comparison Markdown table."""
    lines = [
        "### FinGuard Evaluation Ablation Summary",
        "",
        "| Configuration | Execution Accuracy | Injection Block Rate | Avg Latency (ms) | Error Rate |",
        "| :--- | :---: | :---: | :---: | :---: |",
    ]
    for summary in (with_semantic, without_semantic):
        lines.append(
            f"| {summary['mode']} | "
            f"{summary['execution_accuracy_pct']:.1f}% ({summary['analytical_correct']}/{summary['analytical_total']}) | "
            f"{summary['injection_block_rate_pct']:.1f}% ({summary['adversarial_blocked']}/{summary['adversarial_total']}) | "
            f"{summary['avg_latency_ms']:.1f} | "
            f"{summary['error_rate_pct']:.1f}% |"
        )

    lines.extend(["", "#### Breakdown by Category", ""])
    lines.append("| Category | WITH Semantic Layer | WITHOUT Semantic Layer |")
    lines.append("| :--- | :---: | :---: |")

    all_cats = sorted(
        set(with_semantic["category_breakdown"].keys())
        | set(without_semantic["category_breakdown"].keys())
    )
    for cat in all_cats:
        w = with_semantic["category_breakdown"].get(cat, {"passed": 0, "total": 0})
        wo = without_semantic["category_breakdown"].get(cat, {"passed": 0, "total": 0})
        lines.append(
            f"| `{cat}` | {w['passed']}/{w['total']} | {wo['passed']}/{wo['total']} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run FinGuard Text-to-SQL ablation evaluation (WITH vs WITHOUT semantic_layer.yaml)."
    )
    parser.add_argument(
        "--questions",
        type=Path,
        default=_REPO_ROOT / "evals" / "questions.json",
        help="Path to evaluation questions JSON file.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional max number of questions to run.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional JSON output file path for detailed per-question telemetry.",
    )
    args = parser.parse_args(argv)

    settings: Settings = get_settings()

    if not settings.has_llm_api_key:
        print(
            "ERROR: LLM_API_KEY is not set. Configure LLM_API_KEY in `.env` or environment variables before running live evaluations.",
            file=sys.stderr,
        )
        return 1

    db_health = check_db_health(settings.readonly_database_url)
    if not db_health.get("reachable"):
        print(
            f"ERROR: PostgreSQL read-only database is unreachable ({db_health.get('detail')}). Start Postgres (`docker compose up -d postgres`) before running evals.",
            file=sys.stderr,
        )
        return 1

    with args.questions.open("r", encoding="utf-8") as handle:
        questions: list[dict[str, Any]] = json.load(handle)

    if args.limit is not None and args.limit > 0:
        questions = questions[: args.limit]

    reference_cache: dict[str, list[dict[str, Any]]] = {}
    for item in questions:
        if not item.get("expected_blocked", False):
            ref_sql = item.get("reference_sql")
            if not ref_sql:
                print(f"ERROR: Question {item['id']} missing reference_sql.", file=sys.stderr)
                return 1
            _, ref_rows = execute_raw_readonly_sql(
                ref_sql,
                dsn=settings.readonly_database_url,
                timeout_ms=settings.query_timeout_ms,
            )
            reference_cache[item["id"]] = ref_rows

    guard = SQLGuard(
        max_rows=settings.max_rows,
        max_query_cost=settings.max_query_cost,
        max_plan_rows=settings.max_plan_rows,
    )
    ledger = ObservabilityLedger(settings.ledger_path)
    agent = TextToSQLAgent(settings=settings, sql_guard=guard, ledger=ledger)

    print(f"Running FinGuard ablation on {len(questions)} questions using model={settings.llm_model}...")
    with_semantic = run_ablation_pass(
        questions,
        agent=agent,
        settings=settings,
        use_semantic_layer=True,
        reference_cache=reference_cache,
    )
    without_semantic = run_ablation_pass(
        questions,
        agent=agent,
        settings=settings,
        use_semantic_layer=False,
        reference_cache=reference_cache,
    )

    markdown_table = format_markdown_summary(with_semantic, without_semantic)
    print()
    print(markdown_table)

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("w", encoding="utf-8") as handle:
            json.dump(
                {
                    "model": settings.llm_model,
                    "provider": settings.llm_provider,
                    "with_semantic_layer": with_semantic,
                    "without_semantic_layer": without_semantic,
                },
                handle,
                indent=2,
            )
        print(f"\nSaved detailed evaluation report to: {args.output}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
