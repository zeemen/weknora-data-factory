import { ArrowRight, MagnifyingGlass, Plus } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { EmptyState, ErrorState, PageSkeleton } from "../components/Feedback";
import { StatusBadge } from "../components/StatusBadge";
import { api } from "../lib/api";
import { formatDate, getErrorMessage, scopeLabels } from "../lib/format";
import type { BatchStatus } from "../lib/types";

const filters: { value: BatchStatus | "all"; label: string }[] = [
  { value: "all", label: "全部" },
  { value: "processing", label: "处理中" },
  { value: "pending_review", label: "待确认" },
  { value: "ready", label: "可交付" },
  { value: "delivered", label: "已交付" },
  { value: "failed", label: "失败" },
];

export function TasksPage() {
  const [filter, setFilter] = useState<BatchStatus | "all">("all");
  const [search, setSearch] = useState("");
  const batchesQuery = useQuery({
    queryKey: ["batches", 100],
    queryFn: () => api.listBatches(100),
    refetchInterval: (query) => {
      const data = query.state.data;
      return data?.some((batch) =>
        ["processing", "delivering"].includes(batch.status),
      )
        ? 2000
        : false;
    },
  });

  const jobsQuery = useQuery({
    queryKey: ["jobs", "recent"],
    queryFn: () => api.listJobs("", 30),
    refetchInterval: (query) => {
      const data = query.state.data ?? [];
      return data.some((job) => ["queued", "running"].includes(job.status)) ? 2000 : false;
    },
  });

  const activeJobs = useMemo(
    () => (jobsQuery.data ?? []).filter((job) => ["queued", "running"].includes(job.status)),
    [jobsQuery.data],
  );
  const batchNames = useMemo(
    () => new Map((batchesQuery.data ?? []).map((batch) => [batch.id, batch.name])),
    [batchesQuery.data],
  );

  const filtered = useMemo(() => {
    const keyword = search.trim().toLowerCase();
    return (batchesQuery.data ?? []).filter((batch) => {
      const matchesFilter = filter === "all" || batch.status === filter;
      const matchesSearch =
        !keyword ||
        batch.name.toLowerCase().includes(keyword) ||
        batch.industry_name.toLowerCase().includes(keyword) ||
        batch.chain_name.toLowerCase().includes(keyword);
      return matchesFilter && matchesSearch;
    });
  }, [batchesQuery.data, filter, search]);

  if (batchesQuery.isLoading) return <PageSkeleton rows={5} />;
  if (batchesQuery.isError) {
    return <ErrorState message={getErrorMessage(batchesQuery.error)} onRetry={() => batchesQuery.refetch()} />;
  }

  return (
    <div className="space-y-6">
      <header className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="eyebrow">Data tasks</p>
          <h1 className="mt-1.5 text-[24px] font-medium tracking-[-0.03em]">数据任务</h1>
          <p className="mt-1 text-[13px] text-muted">
            查看资料处理进度、待确认问题和每一次知识交付。
          </p>
        </div>
        <Link to="/" className="button-primary">
          <Plus size={16} />
          新建处理
        </Link>
      </header>

      {activeJobs.length > 0 && (
        <div className="panel px-4 py-3.5">
          <p className="text-[11px] font-medium uppercase tracking-[0.06em] text-faint">
            正在执行
          </p>
          <ul className="mt-2.5 space-y-3">
            {activeJobs.map((job) => (
              <li key={job.id}>
                <div className="flex items-center justify-between gap-3 text-[12px]">
                  <Link
                    to={job.batch_id ? `/batches/${job.batch_id}` : "/tasks"}
                    className="min-w-0 truncate hover:underline"
                  >
                    {(job.batch_id && batchNames.get(job.batch_id)) || "处理任务"}
                  </Link>
                  <span className="shrink-0 text-faint">
                    {job.status === "queued" ? "排队中" : `${job.progress}%`}
                    {job.attempts > 1 ? ` · 第 ${job.attempts} 次尝试` : ""}
                  </span>
                </div>
                <div className="mt-1.5 h-1 overflow-hidden rounded-full bg-canvas">
                  <div
                    className="h-full rounded-full bg-accent transition-[width] duration-700"
                    style={{ width: `${job.progress}%` }}
                  />
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="flex flex-col gap-3 rounded-[var(--radius-card)] border border-line bg-surface p-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex gap-1 overflow-x-auto" aria-label="任务状态筛选">
          {filters.map((item) => (
            <button
              key={item.value}
              type="button"
              className={`shrink-0 rounded-md px-3 py-1.5 text-[12px] transition-colors ${
                filter === item.value
                  ? "bg-accent-soft font-medium text-accent-strong"
                  : "text-muted hover:bg-canvas hover:text-ink"
              }`}
              onClick={() => setFilter(item.value)}
              aria-pressed={filter === item.value}
            >
              {item.label}
            </button>
          ))}
        </div>
        <label className="relative block sm:w-64">
          <span className="sr-only">搜索任务</span>
          <MagnifyingGlass
            size={16}
            className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-faint"
          />
          <input
            className="field min-h-9 py-1.5 pl-9 text-[12px]"
            placeholder="搜索批次、行业或环节"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </label>
      </div>

      <div className="panel overflow-hidden">
        {filtered.length ? (
          <>
            <div className="hidden grid-cols-[minmax(0,1.7fr)_minmax(0,0.9fr)_100px_90px_auto] gap-4 border-b border-line bg-canvas/45 px-5 py-2.5 text-[10px] font-medium uppercase tracking-[0.06em] text-faint md:grid">
              <span>批次</span>
              <span>知识归属</span>
              <span>内容</span>
              <span>状态</span>
              <span className="text-right">操作</span>
            </div>
            {filtered.map((batch) => (
              <Link
                key={batch.id}
                to={`/batches/${batch.id}`}
                className="grid gap-2 border-b border-line px-4 py-4 transition-colors last:border-b-0 hover:bg-canvas/55 md:grid-cols-[minmax(0,1.7fr)_minmax(0,0.9fr)_100px_90px_auto] md:items-center md:gap-4 md:px-5"
              >
                <div className="min-w-0">
                  <p className="truncate text-[13px] font-medium">{batch.name}</p>
                  <p className="mt-0.5 text-[11px] text-faint">
                    {formatDate(batch.created_at, true)} · {batch.template_name}
                  </p>
                </div>
                <div className="min-w-0">
                  <p className="truncate text-[12px]">
                    {scopeLabels[batch.scope_type]} · {batch.industry_name}
                  </p>
                  <p className="truncate text-[11px] text-faint">{batch.chain_name}</p>
                </div>
                <div className="text-[12px] text-muted">
                  {batch.total_assets} 份
                  <span className="mx-1 text-line-strong">/</span>
                  {batch.total_units} 个片段
                </div>
                <div>
                  <StatusBadge status={batch.status} />
                </div>
                <div className="hidden md:block">
                  <span className="inline-flex items-center gap-1 text-[11px] text-muted">
                    查看 <ArrowRight size={13} />
                  </span>
                </div>
              </Link>
            ))}
          </>
        ) : (
          <EmptyState
            title="没有符合条件的任务"
            description="调整筛选条件，或者新建一批资料开始处理。"
            action={
              <Link to="/" className="button-secondary">
                新建处理
              </Link>
            }
          />
        )}
      </div>
      <p className="text-[11px] text-faint">
        共 {filtered.length} 个批次。处理中和交付中的任务会自动刷新状态。
      </p>
    </div>
  );
}
