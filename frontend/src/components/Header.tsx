import { ShieldCheck } from "lucide-react";
import type { ActiveTab, HealthResponse } from "../types";

interface HeaderProps {
  activeTab: ActiveTab;
  onTabChange: (tab: ActiveTab) => void;
  backendOnline: boolean | null;
  health: HealthResponse | null;
  useSemanticLayer: boolean;
  onToggleSemanticLayer: () => void;
}

export function Header({
  activeTab,
  onTabChange,
  backendOnline,
  health,
  useSemanticLayer,
  onToggleSemanticLayer,
}: HeaderProps) {
  const statusDotClass =
    backendOnline === true
      ? "bg-[#065F46]"
      : backendOnline === false
      ? "bg-[#991B1B]"
      : "bg-zinc-400";

  const statusLabel =
    backendOnline === true
      ? "Online"
      : backendOnline === false
      ? "Offline"
      : "Checking";

  const statusPillClass =
    backendOnline === true
      ? "border-[#A7F3D0] bg-[#ECFDF5] text-[#065F46]"
      : backendOnline === false
      ? "border-[#FECACA] bg-[#FEF2F2] text-[#991B1B]"
      : "border-zinc-200 bg-zinc-50 text-zinc-600";

  const healthTitle = health
    ? `API ${health.status} • DB: ${health.database?.status ?? "unknown"} • LLM: ${
        health.llm_configured ? `${health.llm_provider}/${health.llm_model}` : "not configured"
      }`
    : "Checking backend /health endpoint";

  return (
    <header className="sticky top-0 z-20 border-b border-zinc-200 bg-white/95 backdrop-blur">
      <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8">
        {/* Top brand + controls bar */}
        <div className="flex flex-wrap items-center justify-between gap-4 py-3.5">
          <div className="flex items-center gap-3">
            <div className="flex h-8 w-8 items-center justify-center rounded-md border border-zinc-900 bg-[#09090B] text-white">
              <ShieldCheck className="h-4 w-4" />
            </div>
            <div>
              <div className="flex items-baseline gap-2.5">
                <h1 className="text-base font-semibold tracking-tight text-[#09090B]">
                  FinGuard
                </h1>
                <span className="hidden text-xs text-zinc-500 sm:inline">
                  Governed Text-to-SQL &amp; MCP Agent
                </span>
              </div>
              <p className="text-xs text-zinc-500 sm:hidden">
                Governed Text-to-SQL &amp; MCP Agent
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            {/* Semantic Layer (YAML) Toggle Switch */}
            <div className="flex items-center gap-2.5 rounded-md border border-zinc-200 bg-[#FAFAFA] px-3 py-1.5">
              <span className="text-xs font-medium text-zinc-700">
                Semantic Layer (YAML)
              </span>
              <button
                type="button"
                role="switch"
                aria-checked={useSemanticLayer}
                aria-label="Toggle Semantic Layer (YAML)"
                onClick={onToggleSemanticLayer}
                className={`relative inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full border transition-colors focus:outline-none focus:ring-2 focus:ring-zinc-900 focus:ring-offset-1 ${
                  useSemanticLayer
                    ? "border-[#09090B] bg-[#09090B]"
                    : "border-zinc-300 bg-zinc-200"
                }`}
              >
                <span
                  className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white transition-transform ${
                    useSemanticLayer ? "translate-x-4" : "translate-x-0.5"
                  }`}
                />
              </button>
            </div>

            {/* Live Backend Status Pill */}
            <div
              title={healthTitle}
              className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-medium ${statusPillClass}`}
            >
              <span className={`h-1.5 w-1.5 rounded-full ${statusDotClass}`} />
              <span>Backend: {statusLabel}</span>
            </div>
          </div>
        </div>

        {/* Navigation Tabs */}
        <nav className="-mb-px flex items-center gap-6" aria-label="Primary Tabs">
          <button
            type="button"
            onClick={() => onTabChange("playground")}
            className={`border-b-2 pb-2.5 pt-1 text-sm font-medium transition-colors ${
              activeTab === "playground"
                ? "border-[#09090B] text-[#09090B]"
                : "border-transparent text-zinc-500 hover:border-zinc-300 hover:text-zinc-900"
            }`}
          >
            Query Playground
          </button>
          <button
            type="button"
            onClick={() => onTabChange("ledger")}
            className={`border-b-2 pb-2.5 pt-1 text-sm font-medium transition-colors ${
              activeTab === "ledger"
                ? "border-[#09090B] text-[#09090B]"
                : "border-transparent text-zinc-500 hover:border-zinc-300 hover:text-zinc-900"
            }`}
          >
            Audit Ledger
          </button>
        </nav>
      </div>
    </header>
  );
}
