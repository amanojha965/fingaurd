import type { AgentResult, HealthResponse, LedgerResponse } from "./types";

const rawBaseUrl = import.meta.env.VITE_API_URL as string | undefined;
export const API_BASE_URL = (rawBaseUrl || "http://localhost:8000").replace(/\/+$/, "");

export class ApiClientError extends Error {
  public readonly kind: "offline" | "timeout" | "http";
  public readonly statusCode?: number;

  constructor(
    message: string,
    kind: "offline" | "timeout" | "http",
    statusCode?: number
  ) {
    super(message);
    this.name = "ApiClientError";
    this.kind = kind;
    this.statusCode = statusCode;
  }
}

async function fetchWithTimeout(
  url: string,
  options: RequestInit,
  timeoutMs: number
): Promise<Response> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);

  try {
    return await fetch(url, {
      ...options,
      signal: controller.signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new ApiClientError(
        `Request timed out after ${Math.round(timeoutMs / 1000)}s. The backend may be busy or unreachable.`,
        "timeout"
      );
    }
    throw new ApiClientError(
      `Cannot reach FinGuard backend at ${API_BASE_URL}. Ensure the FastAPI server is running.`,
      "offline"
    );
  } finally {
    window.clearTimeout(timer);
  }
}

export async function fetchHealth(): Promise<HealthResponse> {
  const res = await fetchWithTimeout(
    `${API_BASE_URL}/health`,
    { method: "GET" },
    5000
  );
  if (!res.ok) {
    throw new ApiClientError(
      `Health check returned HTTP ${res.status}.`,
      "http",
      res.status
    );
  }
  return (await res.json()) as HealthResponse;
}

export async function runAnalyticsQuery(
  question: string,
  useSemanticLayer: boolean
): Promise<AgentResult> {
  const res = await fetchWithTimeout(
    `${API_BASE_URL}/query`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        question,
        use_semantic_layer: useSemanticLayer,
      }),
    },
    30000
  );

  // FastAPI returns structured AgentResult JSON even on HTTP 503 (missing LLM_API_KEY / DB down)
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }

  if (data && typeof data === "object" && "status" in data && "request_id" in data) {
    return data as AgentResult;
  }

  if (!res.ok) {
    throw new ApiClientError(
      `Query request failed with HTTP ${res.status}.`,
      "http",
      res.status
    );
  }

  throw new ApiClientError("Unexpected response payload from /query endpoint.", "http");
}

export async function fetchLedger(limit = 50): Promise<LedgerResponse> {
  const res = await fetchWithTimeout(
    `${API_BASE_URL}/ledger?limit=${encodeURIComponent(limit)}`,
    { method: "GET" },
    10000
  );
  if (!res.ok) {
    throw new ApiClientError(
      `Failed to fetch audit ledger (HTTP ${res.status}).`,
      "http",
      res.status
    );
  }
  return (await res.json()) as LedgerResponse;
}
