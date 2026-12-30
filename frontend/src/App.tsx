import { useCallback, useEffect, useState } from "react";
import { fetchHealth } from "./api";
import { AuditLedger } from "./components/AuditLedger";
import { Header } from "./components/Header";
import { QueryPlayground } from "./components/QueryPlayground";
import type { ActiveTab, HealthResponse } from "./types";

export function App() {
  const [activeTab, setActiveTab] = useState<ActiveTab>("playground");
  const [useSemanticLayer, setUseSemanticLayer] = useState(true);
  const [backendOnline, setBackendOnline] = useState<boolean | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [ledgerRefreshSignal, setLedgerRefreshSignal] = useState(0);

  const pollHealth = useCallback(async () => {
    try {
      const data = await fetchHealth();
      setHealth(data);
      setBackendOnline(true);
    } catch {
      setBackendOnline(false);
      setHealth(null);
    }
  }, []);

  useEffect(() => {
    void pollHealth();
    const timer = window.setInterval(() => {
      void pollHealth();
    }, 15000);
    return () => window.clearInterval(timer);
  }, [pollHealth]);

  return (
    <div className="min-h-screen bg-white text-[#09090B]">
      <Header
        activeTab={activeTab}
        onTabChange={setActiveTab}
        backendOnline={backendOnline}
        health={health}
        useSemanticLayer={useSemanticLayer}
        onToggleSemanticLayer={() => setUseSemanticLayer((prev) => !prev)}
      />

      <main className="mx-auto max-w-7xl px-4 py-6 sm:px-6 lg:px-8">
        {activeTab === "playground" ? (
          <QueryPlayground
            useSemanticLayer={useSemanticLayer}
            onQueryExecuted={() => setLedgerRefreshSignal((n) => n + 1)}
          />
        ) : (
          <AuditLedger refreshSignal={ledgerRefreshSignal} />
        )}
      </main>
    </div>
  );
}

export default App;
