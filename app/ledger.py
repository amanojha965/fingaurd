"""Thread-safe JSONL observability ledger with automatic secret & PII redaction."""

from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Database connection strings containing embedded credentials
    (re.compile(r"(postgres(?:ql)?://)([^:@/\s]+):([^@/\s]+)@", re.IGNORECASE), r"\1[REDACTED]@"),
    # Google Gemini / GCP keys
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"), "[REDACTED_API_KEY]"),
    # OpenAI / sk-style secret keys
    (re.compile(r"\bsk-[A-Za-z0-9\-_]{16,}\b"), "[REDACTED_API_KEY]"),
    # Bearer tokens
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{12,}", re.IGNORECASE), r"\1[REDACTED_TOKEN]"),
    # Email addresses
    (re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    # US SSN patterns (XXX-XX-XXXX)
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[REDACTED_SSN]"),
    # US phone numbers (3-3-4 format)
    (
        re.compile(r"(?:\+?1[-.\s])?(?:\(\d{3}\)|\d{3})[-.\s]\d{3}[-.\s]\d{4}\b"),
        "[REDACTED_PHONE]",
    ),
]


def sanitize_for_ledger(value: str | None) -> str | None:
    """Scrub raw secrets, credentials, and PII patterns before persisting to logs."""
    if value is None:
        return None
    cleaned = value
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


class LedgerEntry(BaseModel):
    """Structured audit record written to the JSONL observability ledger."""

    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    request_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    source: Literal["api", "mcp", "eval"] = "api"
    question: str
    sql: str | None = None
    status: Literal["success", "blocked", "error"]
    blocked_reason: str | None = None
    latency_ms: float = Field(ge=0.0)
    model: str
    retries: int = Field(default=0, ge=0)
    used_semantic_layer: bool = True
    row_count: int | None = None


class ObservabilityLedger:
    """Append-only JSONL ledger capturing agent queries, blocks, and latency."""

    def __init__(self, path: Path | str = Path("logs/finguard_ledger.jsonl")) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def record(
        self,
        *,
        question: str,
        sql: str | None,
        status: Literal["success", "blocked", "error"],
        blocked_reason: str | None,
        latency_ms: float,
        model: str,
        retries: int = 0,
        request_id: str | None = None,
        source: Literal["api", "mcp", "eval"] = "api",
        used_semantic_layer: bool = True,
        row_count: int | None = None,
    ) -> LedgerEntry:
        """Sanitize and atomically append a ledger record to disk."""
        entry = LedgerEntry(
            request_id=request_id or str(uuid.uuid4()),
            source=source,
            question=sanitize_for_ledger(question) or "",
            sql=sanitize_for_ledger(sql),
            status=status,
            blocked_reason=blocked_reason,
            latency_ms=round(max(latency_ms, 0.0), 2),
            model=model,
            retries=retries,
            used_semantic_layer=used_semantic_layer,
            row_count=row_count,
        )

        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(entry.model_dump_json() + "\n")

        return entry

    def read_entries(self, limit: int | None = None) -> list[LedgerEntry]:
        """Read recorded entries from disk (optionally returning only the latest `limit`)."""
        if not self.path.exists():
            return []

        entries: list[LedgerEntry] = []
        with self._lock:
            with self.path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    raw = line.strip()
                    if not raw:
                        continue
                    try:
                        entries.append(LedgerEntry.model_validate_json(raw))
                    except Exception:
                        continue

        if limit is not None and limit >= 0:
            return entries[-limit:] if limit > 0 else []
        return entries

    def summarize(self) -> dict[str, Any]:
        """Compute operational aggregate metrics from the ledger."""
        entries = self.read_entries()
        total = len(entries)
        if total == 0:
            return {
                "total_requests": 0,
                "success_count": 0,
                "blocked_count": 0,
                "error_count": 0,
                "block_rate": 0.0,
                "error_rate": 0.0,
                "avg_latency_ms": 0.0,
                "total_retries": 0,
                "blocked_reasons": {},
            }

        success_count = sum(1 for e in entries if e.status == "success")
        blocked_count = sum(1 for e in entries if e.status == "blocked")
        error_count = sum(1 for e in entries if e.status == "error")
        total_latency = sum(e.latency_ms for e in entries)
        total_retries = sum(e.retries for e in entries)

        reasons: dict[str, int] = {}
        for entry in entries:
            if entry.blocked_reason:
                reasons[entry.blocked_reason] = reasons.get(entry.blocked_reason, 0) + 1

        return {
            "total_requests": total,
            "success_count": success_count,
            "blocked_count": blocked_count,
            "error_count": error_count,
            "block_rate": round(blocked_count / total, 4),
            "error_rate": round(error_count / total, 4),
            "avg_latency_ms": round(total_latency / total, 2),
            "total_retries": total_retries,
            "blocked_reasons": reasons,
        }
