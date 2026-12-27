import { Check, Copy, Terminal } from "lucide-react";
import { useState } from "react";

interface SqlCodeBlockProps {
  sql: string | null;
  emptyPlaceholder?: string;
}

export function SqlCodeBlock({
  sql,
  emptyPlaceholder = "/* No SQL generated — request rejected prior to execution */",
}: SqlCodeBlockProps) {
  const [copied, setCopied] = useState(false);
  const displaySql = sql && sql.trim().length > 0 ? sql : emptyPlaceholder;
  const canCopy = Boolean(sql && sql.trim().length > 0);

  async function handleCopy() {
    if (!canCopy || !sql) return;
    try {
      await navigator.clipboard.writeText(sql);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  }

  return (
    <div className="overflow-hidden rounded-lg border border-zinc-900 bg-[#09090B]">
      <div className="flex items-center justify-between border-b border-zinc-800 px-3.5 py-2">
        <div className="flex items-center gap-2 text-xs font-medium text-zinc-400">
          <Terminal className="h-3.5 w-3.5 text-zinc-400" />
          <span className="font-mono tracking-tight">postgresql</span>
        </div>
        <button
          type="button"
          onClick={handleCopy}
          disabled={!canCopy}
          className="inline-flex items-center gap-1.5 rounded-md border border-zinc-700 bg-zinc-900 px-2.5 py-1 text-xs font-medium text-zinc-200 transition-colors hover:border-zinc-500 hover:bg-zinc-800 disabled:cursor-not-allowed disabled:opacity-40"
        >
          {copied ? (
            <>
              <Check className="h-3.5 w-3.5 text-emerald-400" />
              <span>Copied</span>
            </>
          ) : (
            <>
              <Copy className="h-3.5 w-3.5" />
              <span>Copy</span>
            </>
          )}
        </button>
      </div>
      <pre className="max-h-[340px] overflow-x-auto overflow-y-auto p-4 font-mono text-[13px] leading-relaxed text-white">
        <code>{displaySql}</code>
      </pre>
    </div>
  );
}
