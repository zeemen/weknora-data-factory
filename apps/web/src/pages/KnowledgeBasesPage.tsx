import { ArrowSquareOut, CheckCircle, Database, Plugs, Warning } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { EmptyState, ErrorState, PageSkeleton } from "../components/Feedback";
import { PlainBadge } from "../components/StatusBadge";
import { api } from "../lib/api";
import { formatDate, getErrorMessage } from "../lib/format";

export function KnowledgeBasesPage() {
  const statusQuery = useQuery({
    queryKey: ["weknora-status"],
    queryFn: api.getWeKnoraStatus,
  });
  const deliveriesQuery = useQuery({
    queryKey: ["deliveries"],
    queryFn: api.listDeliveries,
  });

  if (statusQuery.isLoading || deliveriesQuery.isLoading) return <PageSkeleton rows={4} />;
  if (statusQuery.isError || deliveriesQuery.isError) {
    return (
      <ErrorState
        message={getErrorMessage(statusQuery.error ?? deliveriesQuery.error)}
        onRetry={() => {
          statusQuery.refetch();
          deliveriesQuery.refetch();
        }}
      />
    );
  }

  const status = statusQuery.data;
  const deliveries = deliveriesQuery.data ?? [];

  return (
    <div className="space-y-6">
      <header>
        <p className="eyebrow">Knowledge bases</p>
        <h1 className="mt-1.5 text-[24px] font-medium tracking-[-0.03em]">知识库</h1>
        <p className="mt-1 text-[13px] text-muted">
          查看知识交付目标、接入状态和每一次导入记录。
        </p>
      </header>

      <div className="grid gap-4 md:grid-cols-[minmax(0,1fr)_340px]">
        <section className="panel p-5">
          <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
            <div className="flex items-start gap-3">
              <span className="grid size-10 shrink-0 place-items-center rounded-[9px] bg-accent-soft text-accent">
                <Database size={20} />
              </span>
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-[14px] font-medium">WeKnora</h2>
                  <PlainBadge tone={status?.mock_mode ? "warning" : "success"}>
                    {status?.mode_label}
                  </PlainBadge>
                </div>
                <p className="mt-1 max-w-xl text-[12px] leading-5 text-muted">
                  知识库、索引、检索和问答由 WeKnora 负责。本产品只交付已处理、已确认的知识内容，不复制
                  Chunk 和向量数据。
                </p>
              </div>
            </div>
            <a
              href="https://weknora.weixin.qq.com/"
              target="_blank"
              rel="noreferrer"
              className="button-secondary shrink-0 min-h-9 px-3 text-[11px]"
            >
              WeKnora 文档
              <ArrowSquareOut size={14} />
            </a>
          </div>
          <div className="mt-5 grid gap-2 border-t border-line pt-4 text-[11px] sm:grid-cols-2">
            <div className="flex items-center justify-between gap-3 rounded-[8px] bg-canvas/65 px-3 py-2.5">
              <span className="text-muted">目标知识库</span>
              <span className="truncate">{status?.default_kb_id || "尚未配置"}</span>
            </div>
            <div className="flex items-center justify-between gap-3 rounded-[8px] bg-canvas/65 px-3 py-2.5">
              <span className="text-muted">服务地址</span>
              <span className="truncate">{status?.base_url || "演示模式"}</span>
            </div>
          </div>
        </section>

        <aside className="panel p-5">
          <div className="flex items-center gap-2">
            <Plugs size={17} className="text-muted" />
            <p className="eyebrow">接入方式</p>
          </div>
          {status?.mock_mode ? (
            <>
              <p className="mt-3 text-[12px] leading-5 text-muted">
                当前为开发演示模式。导入动作会完整记录，但不会写入真实知识库。
              </p>
              <div className="mt-3 rounded-[8px] border border-warning/20 bg-warning-soft p-3 text-[11px] leading-5 text-warning">
                <div className="flex items-start gap-2">
                  <Warning size={15} className="mt-0.5 shrink-0" />
                  设置 `WEKNORA_MOCK_MODE=false`，并填写地址、API Key 和目标知识库后即可切换真实交付。
                </div>
              </div>
            </>
          ) : (
            <div className="mt-3 flex items-start gap-2 rounded-[8px] border border-success/20 bg-success-soft p-3 text-[11px] leading-5 text-success">
              <CheckCircle size={15} className="mt-0.5 shrink-0" />
              已连接 WeKnora。交付时将通过官方 API 写入目标知识库。
            </div>
          )}
        </aside>
      </div>

      <section>
        <div className="mb-3">
          <h2 className="text-[15px] font-medium">交付记录</h2>
          <p className="mt-0.5 text-[12px] text-muted">每批知识内容的目标、模式和导入结果</p>
        </div>
        <div className="panel overflow-hidden">
          {deliveries.length ? (
            <>
              <div className="hidden grid-cols-[minmax(0,1.5fr)_minmax(0,0.8fr)_90px_90px_110px] gap-4 border-b border-line bg-canvas/45 px-5 py-2.5 text-[10px] font-medium uppercase tracking-[0.06em] text-faint md:grid">
                <span>批次</span>
                <span>目标知识库</span>
                <span>模式</span>
                <span>状态</span>
                <span>时间</span>
              </div>
              {deliveries.map((delivery) => (
                <div
                  key={delivery.id}
                  className="grid gap-2 border-b border-line px-4 py-3.5 last:border-b-0 md:grid-cols-[minmax(0,1.5fr)_minmax(0,0.8fr)_90px_90px_110px] md:items-center md:gap-4 md:px-5"
                >
                  <div className="min-w-0">
                    <p className="truncate text-[12px] font-medium">{delivery.batch_name}</p>
                    <p className="mt-0.5 truncate text-[10px] text-faint">{delivery.message}</p>
                  </div>
                  <p className="truncate text-[11px] text-muted">{delivery.target_kb_name}</p>
                  <PlainBadge tone={delivery.mode === "mock" ? "warning" : "neutral"}>
                    {delivery.mode === "mock" ? "演示" : "正式"}
                  </PlainBadge>
                  <PlainBadge tone={delivery.status === "completed" ? "success" : "danger"}>
                    {delivery.status === "completed" ? "已完成" : "失败"}
                  </PlainBadge>
                  <span className="text-[10px] text-faint">
                    {formatDate(delivery.created_at, true)}
                    {delivery.created_by_name ? ` · ${delivery.created_by_name}` : ""}
                  </span>
                </div>
              ))}
            </>
          ) : (
            <EmptyState
              title="还没有交付记录"
              description="批次确认完成后点击“导入 WeKnora”，交付结果会显示在这里。"
            />
          )}
        </div>
      </section>
    </div>
  );
}
