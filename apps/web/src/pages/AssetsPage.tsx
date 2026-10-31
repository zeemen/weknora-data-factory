import { Books, MagnifyingGlass } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useDeferredValue, useState } from "react";
import { Link } from "react-router-dom";
import { EmptyState, ErrorState, PageSkeleton } from "../components/Feedback";
import { PlainBadge } from "../components/StatusBadge";
import { api } from "../lib/api";
import { formatDate, getErrorMessage, scopeLabels, truncate, unitTypeLabels } from "../lib/format";
import type { ScopeType } from "../lib/types";

const scopeFilters: { value: "" | ScopeType; label: string }[] = [
  { value: "", label: "全部" },
  { value: "industry", label: "行业知识" },
  { value: "chain", label: "产业知识" },
  { value: "enterprise", label: "企业知识" },
];

export function AssetsPage() {
  const [scope, setScope] = useState<"" | ScopeType>("");
  const [search, setSearch] = useState("");
  const deferredSearch = useDeferredValue(search);
  const unitsQuery = useQuery({
    queryKey: ["units", deferredSearch, scope],
    queryFn: () => api.listUnits(deferredSearch, scope),
  });

  if (unitsQuery.isLoading) return <PageSkeleton rows={5} />;
  if (unitsQuery.isError) {
    return (
      <ErrorState
        message={getErrorMessage(unitsQuery.error)}
        onRetry={() => unitsQuery.refetch()}
      />
    );
  }

  return (
    <div className="space-y-6">
      <header>
        <p className="eyebrow">Knowledge assets</p>
        <h1 className="mt-1.5 text-[24px] font-medium tracking-[-0.03em]">数据资产</h1>
        <p className="mt-1 text-[13px] text-muted">
          查看已经加工成知识片段的内容、分类属性和原文来源。
        </p>
      </header>

      <div className="flex flex-col gap-3 rounded-[var(--radius-card)] border border-line bg-surface p-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex gap-1 overflow-x-auto" aria-label="知识归属筛选">
          {scopeFilters.map((item) => (
            <button
              key={item.value}
              type="button"
              className={`shrink-0 rounded-md px-3 py-1.5 text-[12px] ${
                scope === item.value
                  ? "bg-accent-soft font-medium text-accent-strong"
                  : "text-muted hover:bg-canvas hover:text-ink"
              }`}
              onClick={() => setScope(item.value)}
              aria-pressed={scope === item.value}
            >
              {item.label}
            </button>
          ))}
        </div>
        <label className="relative block sm:w-64">
          <span className="sr-only">搜索数据资产</span>
          <MagnifyingGlass
            size={16}
            className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-faint"
          />
          <input
            className="field min-h-9 py-1.5 pl-9 text-[12px]"
            placeholder="搜索知识内容"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </label>
      </div>

      <div className="panel overflow-hidden">
        {unitsQuery.data?.items.length ? (
          <>
            <div className="hidden grid-cols-[minmax(0,1.8fr)_110px_120px_150px] gap-4 border-b border-line bg-canvas/45 px-5 py-2.5 text-[10px] font-medium uppercase tracking-[0.06em] text-faint md:grid">
              <span>知识内容</span>
              <span>类型</span>
              <span>归属</span>
              <span>来源</span>
            </div>
            {unitsQuery.data.items.map((unit) => {
              const scopeType = String(unit.metadata_json.scope_type ?? "") as ScopeType;
              return (
                <article
                  key={unit.id}
                  className="grid gap-2 border-b border-line px-4 py-4 last:border-b-0 md:grid-cols-[minmax(0,1.8fr)_110px_120px_150px] md:items-center md:gap-4 md:px-5"
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <Books size={15} className="shrink-0 text-muted" />
                      <h2 className="truncate text-[13px] font-medium">{unit.title}</h2>
                    </div>
                    <p className="mt-1 text-[11px] leading-5 text-muted">
                      {truncate(unit.content.replace(/\n/g, " "), 120)}
                    </p>
                  </div>
                  <div>
                    <PlainBadge>{unitTypeLabels[unit.unit_type] ?? unit.unit_type}</PlainBadge>
                  </div>
                  <div className="text-[11px] text-muted">
                    {scopeType ? scopeLabels[scopeType] : "未分类"}
                    <p className="mt-0.5 text-[10px] text-faint">置信度 {unit.confidence}%</p>
                  </div>
                  <div className="min-w-0 text-[10px] text-faint">
                    <p className="truncate">{unit.asset_name}</p>
                    <p className="mt-0.5 truncate">
                      {unit.source_locator} · {formatDate(unit.created_at)}
                    </p>
                  </div>
                </article>
              );
            })}
          </>
        ) : (
          <EmptyState
            title="还没有数据资产"
            description="完成第一批资料处理后，知识片段、分类属性和来源会集中显示在这里。"
            action={
              <Link to="/" className="button-secondary">
                新建处理
              </Link>
            }
          />
        )}
      </div>
      <p className="text-[11px] text-faint">
        显示 {unitsQuery.data?.items.length ?? 0} 条，共 {unitsQuery.data?.total ?? 0} 条知识片段。
      </p>
    </div>
  );
}
