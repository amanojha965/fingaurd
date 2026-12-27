import type { QueryStatus } from "../types";

interface StatusBadgeProps {
  status: QueryStatus;
  passedLabel?: string;
  blockedLabel?: string;
  errorLabel?: string;
}

export function StatusBadge({
  status,
  passedLabel = "AST PASSED",
  blockedLabel = "BLOCKED",
  errorLabel = "ERROR",
}: StatusBadgeProps) {
  if (status === "success") {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-md border border-[#A7F3D0] bg-[#ECFDF5] px-2 py-0.5 text-[11px] font-medium tracking-wide text-[#065F46]">
        <span className="h-1.5 w-1.5 rounded-full bg-[#065F46]" aria-hidden="true" />
        {passedLabel}
      </span>
    );
  }

  if (status === "blocked") {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-md border border-[#FECACA] bg-[#FEF2F2] px-2 py-0.5 text-[11px] font-medium tracking-wide text-[#991B1B]">
        <span className="h-1.5 w-1.5 rounded-full bg-[#991B1B]" aria-hidden="true" />
        {blockedLabel}
      </span>
    );
  }

  return (
    <span className="inline-flex items-center gap-1.5 rounded-md border border-zinc-300 bg-zinc-100 px-2 py-0.5 text-[11px] font-medium tracking-wide text-zinc-800">
      <span className="h-1.5 w-1.5 rounded-full bg-zinc-600" aria-hidden="true" />
      {errorLabel}
    </span>
  );
}
