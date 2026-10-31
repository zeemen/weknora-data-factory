import { ArrowClockwise, FolderOpen } from "@phosphor-icons/react";
import type { ReactNode } from "react";

export function PageSkeleton({ rows = 3 }: { rows?: number }) {
  return (
    <div className="space-y-3" aria-label="正在加载">
      <div className="skeleton h-8 w-56" />
      <div className="skeleton h-4 w-80 max-w-full" />
      <div className="panel mt-6 p-5">
        {Array.from({ length: rows }, (_, index) => (
          <div
            key={index}
            className="flex items-center justify-between gap-5 border-b border-line py-4 last:border-b-0"
          >
            <div className="min-w-0 flex-1 space-y-2">
              <div className="skeleton h-4 w-[42%]" />
              <div className="skeleton h-3 w-[68%]" />
            </div>
            <div className="skeleton h-7 w-20" />
          </div>
        ))}
      </div>
    </div>
  );
}

export function ErrorState({
  message,
  onRetry,
}: {
  message: string;
  onRetry?: () => void;
}) {
  return (
    <div className="panel flex flex-col items-center px-6 py-12 text-center">
      <div className="mb-4 grid size-11 place-items-center rounded-full bg-danger-soft text-danger">
        <ArrowClockwise size={21} />
      </div>
      <h2 className="text-[15px] font-medium">暂时没有加载成功</h2>
      <p className="mt-1 max-w-md text-[13px] text-muted">{message}</p>
      {onRetry && (
        <button type="button" className="button-secondary mt-5" onClick={onRetry}>
          重新加载
        </button>
      )}
    </div>
  );
}

export function EmptyState({
  title,
  description,
  action,
}: {
  title: string;
  description: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center px-6 py-12 text-center">
      <div className="mb-4 grid size-11 place-items-center rounded-full bg-canvas text-muted">
        <FolderOpen size={21} />
      </div>
      <h3 className="text-[14px] font-medium">{title}</h3>
      <p className="mt-1 max-w-md text-[13px] text-muted">{description}</p>
      {action && <div className="mt-5">{action}</div>}
    </div>
  );
}
