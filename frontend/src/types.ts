export type ActiveTab = "playground" | "ledger";

export type QueryStatus = "success" | "blocked" | "error";

export interface HealthResponse {
  status: string;
  app_name: string;
  version: string;
  database: {
    status: string;
    reachable: boolean;
    detail?: string;
  };
  llm_configured: boolean;
  llm_provider: string;
  llm_model: string;
  timestamp: string;
}

export interface AgentResult {
  request_id: string;
  question: string;
  status: QueryStatus;
  sql: string | null;
  columns: string[];
  rows: Record<string, unknown>[];
  row_count: number;
  truncated?: boolean;
  estimated_cost: number | null;
  estimated_plan_rows?: number | null;
  blocked_reason: string | null;
  error: string | null;
  answer_summary: string;
  answer_verified?: boolean;
  latency_ms: number;
  retries: number;
  model: string;
  used_semantic_layer: boolean;
}

export interface LedgerEntry {
  timestamp: string;
  request_id: string;
  source: "api" | "mcp" | "eval";
  question: string;
  sql: string | null;
  status: QueryStatus;
  blocked_reason: string | null;
  latency_ms: number;
  model: string;
  retries: number;
  used_semantic_layer: boolean;
  row_count: number | null;
}

export interface LedgerSummary {
  total_requests: number;
  success_count: number;
  blocked_count: number;
  error_count: number;
  block_rate: number;
  error_rate: number;
  avg_latency_ms: number;
  total_retries: number;
  blocked_reasons: Record<string, number>;
}

export interface LedgerResponse {
  entries: LedgerEntry[];
  count: number;
  summary: LedgerSummary;
}
