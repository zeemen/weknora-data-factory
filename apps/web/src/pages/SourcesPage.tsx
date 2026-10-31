import { ArrowRight, CalendarBlank, FolderSimple, HardDrives, Plus } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { EmptyState, ErrorState, PageSkeleton } from "../components/Feedback";
import { StatusBadge } from "../components/StatusBadge";
import { api } from "../lib/api";
import { formatDate, getErrorMessage } from "../lib/format";

export function SourcesPage() {
  const batchesQuery = useQuery({
    queryKey: ["batches", 100],
    queryFn: () => api.listBatches(100),
  });

  if (batchesQuery.isLoading) return <PageSkeleton rows={4} />;
  if (batchesQuery.isError) {
    return (
      <ErrorState
        message={getErrorMessage(batchesQuery.error)}
        onRetry={() => batchesQuery.refetch()}
      />
    );
  }

  return (
    <div className="space-y-6">
      <header className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="eyebrow">Sources</p>
          <h1 className="mt-1.5 text-[24px] font-medium tracking-[-0.03em]">数据源</h1>
          <p className="mt-1 text-[13px] text-muted">
            管理资料从哪里来，以及下一轮需要检查和更新的内容。
          </p>
        </div>
        <Link to="/" className="button-primary">
          <Plus size={16} />
          添加资料
        </Link>
      </header>

      <div className="grid gap-4 md:grid-cols-[minmax(0,1fr)_300px]">
        <section className="panel p-5">
          <div className="flex items-start justify-between gap-4">
            <div className="flex items-start gap-3">
              <span className="grid size-10 shrink-0 place-items-center rounded-[9px] bg-accent-soft text-accent">
                <HardDrives size={20} />
              </span>
              <div>
                <h2 className="text-[14px] font-medium">本地上传</h2>
                <p className="mt-1 max-w-lg text-[12px] leading-5 text-muted">
                  从电脑添加文档、表格、图片和音视频。每次上传都会保留原始文件、内容指纹和处理记录。
                </p>
              </div>
            </div>
            <span className="rounded-full border border-success/20 bg-success-soft px-2 py-0.5 text-[10px] text-success">
              可用
            </span>
          </div>
        </section>

        <section className="panel p-5">
          <div className="flex items-center justify-between gap-2">
            <p className="eyebrow">计划任务</p>
            <CalendarBlank size={17} className="text-faint" />
          </div>
          <h2 className="mt-2 text-[14px] font-medium">每周检查资料变化</h2>
          <p className="mt-1 text-[11px] leading-5 text-muted">
            下一里程碑将加入周期调度、增量识别和待确认批次。
          </p>
          <span className="mt-3 inline-block rounded-full bg-canvas px-2 py-1 text-[10px] text-muted">
            规划中
          </span>
        </section>
      </div>

      <section>
        <div className="mb-3 flex items-end justify-between gap-3">
          <div>
            <h2 className="text-[15px] font-medium">最近导入的资料</h2>
            <p className="mt-0.5 text-[12px] text-muted">以处理批次为单位保留来源和结果</p>
          </div>
        </div>
        <div className="panel overflow-hidden">
          {batchesQuery.data?.length ? (
            batchesQuery.data.map((batch) => (
              <Link
                key={batch.id}
                to={`/batches/${batch.id}`}
                className="flex flex-col gap-3 border-b border-line px-4 py-4 transition-colors last:border-b-0 hover:bg-canvas/55 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="flex min-w-0 items-center gap-3">
                  <span className="grid size-9 shrink-0 place-items-center rounded-md bg-canvas text-muted">
                    <FolderSimple size={17} />
                  </span>
                  <div className="min-w-0">
                    <p className="truncate text-[13px] font-medium">{batch.name}</p>
                    <p className="mt-0.5 text-[11px] text-faint">
                      {batch.total_assets} 份资料 · {formatDate(batch.created_at, true)} ·{" "}
                      {batch.chain_name}
                    </p>
                  </div>
                </div>
                <div className="flex items-center gap-3">
                  <StatusBadge status={batch.status} />
                  <ArrowRight size={14} className="text-faint" />
                </div>
              </Link>
            ))
          ) : (
            <EmptyState
              title="还没有数据源记录"
              description="添加资料后，来源批次会显示在这里。"
              action={
                <Link to="/" className="button-secondary">
                  添加资料
                </Link>
              }
            />
          )}
        </div>
      </section>
    </div>
  );
}
