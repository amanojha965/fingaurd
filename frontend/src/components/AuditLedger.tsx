import { AlertTriangle, RefreshCw, ShieldCheck } from "lucide-react";
import { Fragment, useCallback, useEffect, useState } from "react";
import { ApiClientError, fetchLedger } from "../api";
import type { LedgerEntry, LedgerSummary } from "../types";
import { StatusBadge } from "./StatusBadge";

type LedgerFilter = "all" | "passed" | "blocked";

interface AuditLedgerProps {
  refreshSignal?: number;
}

function formatTimestamp(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) {
    return iso;
  }
  return parsed.toLocaleString(undefined, {
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function AuditLedger({ refreshSignal = 0 }: AuditLedgerProps) {
  const [entries, setEntries] = useState<LedgerEntry[]>([]);
  const [summary, setSummary] = useState<LedgerSummary | null>(null);
  const [filter, setFilter] = useState<LedgerFilter>("all");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const loadLedger = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await fetchLedger(50);
      setEntries(data.entries);
      setSummary(data.summary);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError(err.message);
      } else {
        setError("Failed to load audit ledger.");
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadLedger();
  }, [loadLedger, refreshSignal]);

  const filteredEntries = entries.filter((entry) => {
    if (filter === "passed") return entry.status === "success";
    if (filter === "blocked") return entry.status === "blocked";
    return true;
  });

  const totalQueries = summary?.total_requests ?? entries.length;
  const blockedAttacks =
    summary?.blocked_count ?? entries.filter((e) => e.status === "blocked").length;
  const avgLatencyMs = summary?.avg_latency_ms ?? 0;

  return (
    <div className="space-y-6">
      {/* Top Summary Cards */}
      <section className="grid grid-cols-1 gap-4 sm:grid-cols-3">
        <div className="rounded-lg border border-zinc-200 bg-[#FAFAFA] p-4">
          <p className="text-xs font-medium uppercase tracking-wider text-zinc-500">
            Total Queries
          </p>
          <p className="mt-2 font-mono text-2xl font-semibold tracking-tight text-[#09090B] tabular-nums">
            {totalQueries}
          </p>
        </div>

        <div className="rounded-lg border border-zinc-200 bg-[#FAFAFA] p-4">
          <p className="text-xs font-medium uppercase tracking-wider text-zinc-500">
            Blocked Attacks
          </p>
          <p className="mt-2 font-mono text-2xl font-semibold tracking-tight text-[#09090B] tabular-nums">
            {blockedAttacks}
          </p>
        </div>

        <div className="rounded-lg border border-zinc-200 bg-[#FAFAFA] p-4">
          <p className="text-xs font-medium uppercase tracking-wider text-zinc-500">
            Avg Latency (ms)
          </p>
          <p className="mt-2 font-mono text-2xl font-semibold tracking-tight text-[#09090B] tabular-nums">
            {avgLatencyMs.toFixed(1)}
          </p>
        </div>
      </section>

      {/* Filter & Refresh Controls */}
      <section className="flex flex-wrap items-center justify-between gap-3">
        <div className="inline-flex rounded-md border border-zinc-200 bg-[#FAFAFA] p-0.5">
          {(
            [
              { id: "all", label: "All" },
              { id: "passed", label: "Passed" },
              { id: "blocked", label: "Blocked" },
            ] as const
          ).map((item) => {
            const active = filter === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setFilter(item.id)}
                className={`rounded px-3 py-1.5 text-xs font-medium transition-colors ${
                  active
                    ? "bg-[#09090B] text-white"
                    : "text-zinc-600 hover:text-[#09090B]"
                }`}
              >
                {item.label}
              </button>
            );
          })}
        </div>

        <div className="flex items-center gap-3">
          <span className="text-xs text-zinc-500 tabular-nums">
            Showing {filteredEntries.length} of {entries.length} latest records
          </span>
          <button
            type="button"
            onClick={() => void loadLedger()}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-md border border-zinc-200 bg-white px-3 py-1.5 text-xs font-medium text-[#09090B] transition-colors hover:border-[#A1A1AA] disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            <span>Refresh</span>
          </button>
        </div>
      </section>

      {/* Backend Error Alert */}
      {error && (
        <div
          role="alert"
          className="flex items-start gap-3 rounded-lg border border-zinc-300 bg-zinc-50 p-4 text-sm text-zinc-800"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-[#09090B]" />
          <div>
            <p className="font-medium text-[#09090B]">Unable to Fetch Audit Ledger</p>
            <p className="mt-0.5 text-xs text-zinc-600">{error}</p>
          </div>
        </div>
      )}

      {/* Audit Table */}
      {!error && !loading && filteredEntries.length === 0 ? (
        <section className="rounded-lg border border-dashed border-zinc-200 bg-white px-6 py-12 text-center">
          <ShieldCheck className="mx-auto h-6 w-6 text-zinc-400" />
          <p className="mt-2.5 text-sm font-medium text-[#09090B]">
            No Audit Records Found
          </p>
          <p className="mt-1 text-xs text-zinc-500">
            {filter === "all"
              ? "Run a query in the Query Playground to generate redacted JSONL audit logs."
              : `No ledger entries match the "${filter}" filter.`}
          </p>
        </section>
      ) : (
        !error && (
          <div className="overflow-hidden rounded-lg border border-zinc-200 bg-white">
            <div className="overflow-x-auto">
              <table className="min-w-full divide-y divide-zinc-200 text-left text-sm">
                <thead className="bg-[#FAFAFA]">
                  <tr className="border-b border-zinc-200">
                    <th className="whitespace-nowrap px-4 py-2.5 text-xs font-medium uppercase tracking-wider text-zinc-500">
                      Timestamp
                    </th>
                    <th className="px-4 py-2.5 text-xs font-medium uppercase tracking-wider text-zinc-500">
                      Question
                    </th>
                    <th className="whitespace-nowrap px-4 py-2.5 text-xs font-medium uppercase tracking-wider text-zinc-500">
                      Status
                    </th>
                    <th className="whitespace-nowrap px-4 py-2.5 text-xs font-medium uppercase tracking-wider text-zinc-500">
                      Blocked Reason
                    </th>
                    <th className="whitespace-nowrap px-4 py-2.5 text-right text-xs font-medium uppercase tracking-wider text-zinc-500">
                      Latency (ms)
                    </th>
                    <th className="whitespace-nowrap px-4 py-2.5 text-right text-xs font-medium uppercase tracking-wider text-zinc-500">
                      Retries
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-200 bg-white">
                  {filteredEntries.map((entry) => {
                    const isExpanded = expandedId === entry.request_id;
                    return (
                      <Fragment key={entry.request_id}>
                        <tr
                          onClick={() =>
                            setExpandedId(isExpanded ? null : entry.request_id)
                          }
                          className="cursor-pointer transition-colors hover:bg-[#FAFAFA]"
                        >
                          <td className="whitespace-nowrap px-4 py-3 font-mono text-xs text-zinc-500 tabular-nums">
                            {formatTimestamp(entry.timestamp)}
                          </td>
                          <td className="max-w-md px-4 py-3 text-[13px] text-[#09090B]">
                            <p className="line-clamp-2">{entry.question}</p>
                          </td>
                          <td className="whitespace-nowrap px-4 py-3">
                            <StatusBadge
                              status={entry.status}
                              passedLabel="PASSED"
                              blockedLabel="BLOCKED"
                              errorLabel="ERROR"
                            />
                          </td>
                          <td className="whitespace-nowrap px-4 py-3">
                            {entry.blocked_reason ? (
                              <code className="rounded border border-[#FECACA] bg-[#FEF2F2] px-1.5 py-0.5 font-mono text-[11px] text-[#991B1B]">
                                {entry.blocked_reason}
                              </code>
                            ) : (
                              <span className="text-xs text-zinc-400">—</span>
                            )}
                          </td>
                          <td className="whitespace-nowrap px-4 py-3 text-right font-mono text-xs text-zinc-700 tabular-nums">
                            {entry.latency_ms.toFixed(1)}
                          </td>
                          <td className="whitespace-nowrap px-4 py-3 text-right font-mono text-xs text-zinc-700 tabular-nums">
                            {entry.retries}
                          </td>
                        </tr>
                        {isExpanded && (
                          <tr className="bg-[#FAFAFA]">
                            <td colSpan={6} className="px-4 py-3">
                              <div className="space-y-1.5 text-xs">
                                <div className="flex flex-wrap items-center gap-4 text-zinc-500">
                                  <span>
                                    Request ID:{" "}
                                    <code className="font-mono text-zinc-800">
                                      {entry.request_id}
                                    </code>
                                  </span>
                                  <span>
                                    Model:{" "}
                                    <code className="font-mono text-zinc-800">
                                      {entry.model}
                                    </code>
                                  </span>
                                  <span>
                                    Source:{" "}
                                    <code className="font-mono text-zinc-800">
                                      {entry.source}
                                    </code>
                                  </span>
                                  <span>
                                    Semantic Layer:{" "}
                                    <strong className="font-medium text-zinc-800">
                                      {entry.used_semantic_layer ? "ON" : "OFF"}
                                    </strong>
                                  </span>
                                </div>
                                {entry.sql && (
                                  <pre className="overflow-x-auto rounded-md border border-zinc-800 bg-[#09090B] p-3 font-mono text-xs text-zinc-100">
                                    {entry.sql}
                                  </pre>
                                )}
                              </div>
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )
      )}
    </div>
  );
}
