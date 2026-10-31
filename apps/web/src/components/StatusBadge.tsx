import type { ReactNode } from "react";
import type { BatchStatus } from "../lib/types";
import { statusMeta } from "../lib/format";

const toneClasses = {
  neutral: "bg-canvas text-muted border-line",
  progress: "bg-accent-soft text-accent-strong border-accent/20",
  warning: "bg-warning-soft text-warning border-warning/20",
  success: "bg-success-soft text-success border-success/20",
  danger: "bg-danger-soft text-danger border-danger/20",
};

export function StatusBadge({ status }: { status: BatchStatus }) {
  const meta = statusMeta[status];
  return (
    <span
      className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-2.5 py-1 text-[11px] font-medium ${toneClasses[meta.tone]}`}
    >
      {meta.tone === "progress" && (
        <span className="size-1.5 rounded-full bg-current" aria-hidden="true" />
      )}
      {meta.label}
    </span>
  );
}

export function PlainBadge({
  children,
  tone = "neutral",
}: {
  children: ReactNode;
  tone?: keyof typeof toneClasses;
}) {
  return (
    <span
      className={`inline-flex items-center whitespace-nowrap rounded-full border px-2.5 py-1 text-[11px] font-medium ${toneClasses[tone]}`}
    >
      {children}
    </span>
  );
}
