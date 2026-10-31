import {
  ArrowsClockwise,
  CaretDown,
  CaretUp,
  Check,
  FolderSimple,
  Plus,
  Trash,
  X,
} from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { AttributeInput, buildDefaultAttributes } from "../components/AttributeFields";
import { EmptyState, ErrorState, PageSkeleton } from "../components/Feedback";
import { PlainBadge } from "../components/StatusBadge";
import { useToast } from "../components/Toast";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { formatDate, getErrorMessage } from "../lib/format";
import type {
  BatchAttributes,
  PurposeType,
  ScopeType,
  SourceFeed,
  SourceFeedPayload,
  SourceKind,
  SourcePreview,
  SyncRun,
} from "../lib/types";

const INTERVALS = [
  { value: 0, label: "仅手动同步" },
  { value: 6, label: "每 6 小时" },
  { value: 24, label: "每天" },
  { value: 168, label: "每周" },
  { value: 720, label: "每月" },
];

const STATUS_META: Record<
  string,
  { label: string; tone: "neutral" | "success" | "danger" | "progress" }
> = {
  idle: { label: "尚未同步", tone: "neutral" },
  queued: { label: "排队中", tone: "progress" },
  running: { label: "同步中", tone: "progress" },
  ok: { label: "已同步", tone: "success" },
  failed: { label: "同步失败", tone: "danger" },
};

const purposeByIndustry: Record<string, PurposeType> = {
  education: "education_tutoring",
  tourism: "tourism_guide",
  other: "general",
};

function intervalLabel(hours: number): string {
  return INTERVALS.find((item) => item.value === hours)?.label ?? `每 ${hours} 小时`;
}

export function SourcesPage() {
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { can } = useAuth();
  const canWrite = can("batch:write");

  const [formOpen, setFormOpen] = useState(false);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<string | null>(null);

  const sourcesQuery = useQuery({ queryKey: ["sources"], queryFn: api.listSources });
  const runsQuery = useQuery({ queryKey: ["sync-runs"], queryFn: () => api.listSyncRuns(10) });

  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ["sources"] });
    queryClient.invalidateQueries({ queryKey: ["sync-runs"] });
    queryClient.invalidateQueries({ queryKey: ["batches"] });
  };

  const syncMutation = useMutation({
    mutationFn: (feedId: string) => api.syncSource(feedId),
    onSuccess: (result) => {
      showToast(result.message, "success");
      refresh();
      queryClient.invalidateQueries({ queryKey: ["source-runs", result.feed_id] });
    },
    onError: (error) => showToast(getErrorMessage(error), "error"),
  });

  const toggleMutation = useMutation({
    mutationFn: (input: { feed: SourceFeed; enabled: boolean }) =>
      api.updateSource(input.feed.id, {
        enabled: input.enabled,
        interval_hours: input.feed.interval_hours,
      }),
    onSuccess: (feed) => {
      showToast(feed.enabled ? "已恢复周期同步" : "已暂停周期同步", "success");
      refresh();
    },
    onError: (error) => showToast(getErrorMessage(error), "error"),
  });

  const deleteMutation = useMutation({
    mutationFn: (feedId: string) => api.deleteSource(feedId),
    onSuccess: () => {
      showToast("已删除数据源，已同步的批次和知识单元保留", "success");
      setPendingDelete(null);
      refresh();
    },
    onError: (error) => showToast(getErrorMessage(error), "error"),
  });

  if (sourcesQuery.isLoading) return <PageSkeleton rows={4} />;
  if (sourcesQuery.isError) {
    return (
      <ErrorState
        message={getErrorMessage(sourcesQuery.error)}
        onRetry={() => sourcesQuery.refetch()}
      />
    );
  }

  const feeds = sourcesQuery.data ?? [];

  return (
    <div className="space-y-6">
      <header className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="eyebrow">Sources</p>
          <h1 className="mt-1.5 text-[24px] font-medium tracking-[-0.03em]">数据源</h1>
          <p className="mt-1 max-w-2xl text-[13px] leading-6 text-muted">
            把一个目录或一份远程清单挂成数据源。到点自动比对内容指纹，只把新增和改过的资料建成本次批次，其余不动。
          </p>
        </div>
        {canWrite && (
          <button
            type="button"
            className="button-primary"
            onClick={() => setFormOpen((value) => !value)}
          >
            {formOpen ? <X size={16} /> : <Plus size={16} />}
            {formOpen ? "取消" : "新建数据源"}
          </button>
        )}
      </header>

      {formOpen && (
        <SourceForm
          onClose={() => setFormOpen(false)}
          onCreated={() => {
            setFormOpen(false);
            refresh();
          }}
        />
      )}

      {feeds.length ? (
        <section className="space-y-3">
          {feeds.map((feed) => {
            const meta = STATUS_META[feed.last_status] ?? STATUS_META.idle;
            const expanded = expandedId === feed.id;
            return (
              <div key={feed.id} className="panel p-5">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="flex min-w-0 items-start gap-3">
                    <span className="grid size-10 shrink-0 place-items-center rounded-[9px] bg-accent-soft text-accent">
                      <FolderSimple size={20} />
                    </span>
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <h2 className="text-[14px] font-medium">{feed.name}</h2>
                        <PlainBadge>{feed.kind_label}</PlainBadge>
                        <PlainBadge tone={meta.tone}>{meta.label}</PlainBadge>
                        {!feed.enabled && <PlainBadge tone="neutral">已暂停</PlainBadge>}
                      </div>
                      <p className="mt-1 break-all font-mono text-[11px] text-faint">
                        {feed.location}
                      </p>
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    {canWrite && (
                      <button
                        type="button"
                        className="button-secondary"
                        disabled={syncMutation.isPending}
                        onClick={() => syncMutation.mutate(feed.id)}
                      >
                        <ArrowsClockwise size={14} />
                        立即同步
                      </button>
                    )}
                    <button
                      type="button"
                      className="button-quiet"
                      onClick={() => setExpandedId(expanded ? null : feed.id)}
                    >
                      {expanded ? <CaretUp size={14} /> : <CaretDown size={14} />}
                      同步记录
                    </button>
                  </div>
                </div>

                <dl className="mt-4 grid grid-cols-2 gap-x-4 gap-y-2 border-t border-line pt-3 text-[11px] sm:grid-cols-4">
                  <div>
                    <dt className="text-faint">归属</dt>
                    <dd className="mt-0.5 text-muted">
                      {feed.industry_name} / {feed.chain_name}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-faint">周期</dt>
                    <dd className="mt-0.5 text-muted">
                      {feed.enabled ? intervalLabel(feed.interval_hours) : "已暂停"}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-faint">资料</dt>
                    <dd className="mt-0.5 text-muted">
                      {feed.file_count} 份在源里
                      {feed.missing_count > 0 && (
                        <span className="text-warning"> · {feed.missing_count} 份已消失</span>
                      )}
                      {feed.batch_count > 0 && ` · ${feed.batch_count} 个批次`}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-faint">{feed.next_sync_at ? "下次检查" : "上次同步"}</dt>
                    <dd className="mt-0.5 text-muted">
                      {feed.next_sync_at
                        ? formatDate(feed.next_sync_at, true)
                        : feed.last_sync_at
                          ? formatDate(feed.last_sync_at, true)
                          : "还没跑过"}
                    </dd>
                  </div>
                </dl>

                {feed.last_message && (
                  <p className="mt-2 text-[11px] leading-5 text-muted">{feed.last_message}</p>
                )}

                {canWrite && (
                  <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-line pt-3">
                    <button
                      type="button"
                      className="button-quiet"
                      onClick={() => toggleMutation.mutate({ feed, enabled: !feed.enabled })}
                    >
                      {feed.enabled ? "暂停周期同步" : "恢复周期同步"}
                    </button>
                    {pendingDelete === feed.id ? (
                      <span className="flex items-center gap-2">
                        <button
                          type="button"
                          className="button-quiet text-danger"
                          onClick={() => deleteMutation.mutate(feed.id)}
                        >
                          <Check size={14} />
                          确认删除
                        </button>
                        <button
                          type="button"
                          className="button-quiet"
                          onClick={() => setPendingDelete(null)}
                        >
                          取消
                        </button>
                      </span>
                    ) : (
                      <button
                        type="button"
                        className="button-quiet"
                        onClick={() => setPendingDelete(feed.id)}
                      >
                        <Trash size={14} />
                        删除
                      </button>
                    )}
                    <span className="text-[11px] text-faint">
                      删除只停掉自动同步，已经处理出来的知识单元不会删。
                    </span>
                  </div>
                )}

                {expanded && <FeedRuns feedId={feed.id} />}
              </div>
            );
          })}
        </section>
      ) : (
        <div className="panel">
          <EmptyState
            title="还没有数据源"
            description="挂一个共享盘目录或者一份远程清单，之后每周只需看一次「有哪些变化」。"
            action={
              canWrite ? (
                <button
                  type="button"
                  className="button-secondary"
                  onClick={() => setFormOpen(true)}
                >
                  新建数据源
                </button>
              ) : undefined
            }
          />
        </div>
      )}

      <section>
        <div className="mb-3">
          <h2 className="text-[15px] font-medium">最近同步记录</h2>
          <p className="mt-0.5 text-[12px] text-muted">
            每次同步都留下新增、更新、消失的明细；没有变化也要记一笔，否则分不清「没变」和「没跑」。
          </p>
        </div>
        <div className="panel overflow-hidden">
          {runsQuery.data?.length ? (
            runsQuery.data.map((run) => <RunRow key={run.id} run={run} />)
          ) : (
            <EmptyState
              title="还没有同步记录"
              description="点某个数据源的「立即同步」就能跑第一次。"
            />
          )}
        </div>
      </section>
    </div>
  );
}

function FeedRuns({ feedId }: { feedId: string }) {
  const query = useQuery({
    queryKey: ["source-runs", feedId],
    queryFn: () => api.listSourceRuns(feedId, 10),
  });
  if (query.isLoading) return <p className="mt-3 text-[11px] text-faint">正在读取同步记录…</p>;
  if (!query.data?.length) {
    return <p className="mt-3 text-[11px] text-faint">这个数据源还没同步过。</p>;
  }
  return (
    <div className="mt-3 border-t border-line pt-1">
      {query.data.map((run) => (
        <RunRow key={run.id} run={run} compact />
      ))}
    </div>
  );
}

function RunRow({ run, compact = false }: { run: SyncRun; compact?: boolean }) {
  const failed = run.status === "failed";
  const changed = run.added + run.modified + run.removed;
  const [open, setOpen] = useState(false);
  const detail = run.detail || {};
  const hasDetail =
    (detail.added?.length ?? 0) +
      (detail.modified?.length ?? 0) +
      (detail.removed?.length ?? 0) +
      (detail.skipped?.length ?? 0) >
    0;

  return (
    <div className={`border-b border-line last:border-b-0 ${compact ? "py-2.5" : "px-4 py-3.5"}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          {!compact && (
            <span className="text-[12px] font-medium">{run.feed_name ?? "数据源"}</span>
          )}
          <PlainBadge tone={failed ? "danger" : changed ? "success" : "neutral"}>
            {failed ? "失败" : changed ? "有变化" : "无变化"}
          </PlainBadge>
          <PlainBadge>{run.trigger === "manual" ? "手动" : "定时"}</PlainBadge>
          {run.added > 0 && <span className="text-[11px] text-success">新增 {run.added}</span>}
          {run.modified > 0 && (
            <span className="text-[11px] text-warning">更新 {run.modified}</span>
          )}
          {run.removed > 0 && <span className="text-[11px] text-danger">消失 {run.removed}</span>}
          {run.skipped > 0 && <span className="text-[11px] text-faint">跳过 {run.skipped}</span>}
        </div>
        <div className="flex items-center gap-2">
          <span className="text-[11px] text-faint">{formatDate(run.started_at, true)}</span>
          {hasDetail && (
            <button type="button" className="button-quiet" onClick={() => setOpen(!open)}>
              {open ? <CaretUp size={13} /> : <CaretDown size={13} />}
              明细
            </button>
          )}
        </div>
      </div>
      <p className={`mt-1 text-[11px] leading-5 ${failed ? "text-danger" : "text-muted"}`}>
        {run.message}
      </p>
      {run.batch_id && (
        <Link
          to={`/batches/${run.batch_id}`}
          className="mt-1 inline-flex items-center gap-1 text-[11px] text-accent hover:underline"
        >
          查看本次增量批次
        </Link>
      )}
      {open && hasDetail && (
        <ul className="mt-2 space-y-1 border-l border-line pl-3 text-[11px] leading-5 text-muted">
          {detail.added?.map((item) => (
            <li key={`a-${item.path}`}>
              <span className="text-success">新增</span> {item.path}
            </li>
          ))}
          {detail.modified?.map((item) => (
            <li key={`m-${item.path}`}>
              <span className="text-warning">更新</span> {item.path}
            </li>
          ))}
          {detail.removed?.map((item) => (
            <li key={`r-${item.path}`}>
              <span className="text-danger">消失</span> {item.path}
              <span className="text-faint">（知识单元保留，需要你决定是否下架）</span>
            </li>
          ))}
          {detail.skipped?.map((item) => (
            <li key={`s-${item.path}`}>
              <span className="text-faint">跳过</span> {item.path}
              <span className="text-faint">（{item.reason}）</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function SourceForm({ onClose, onCreated }: { onClose: () => void; onCreated: () => void }) {
  const { showToast } = useToast();
  const optionsQuery = useQuery({
    queryKey: ["catalog-options"],
    queryFn: api.getOptions,
    staleTime: 10 * 60 * 1000,
  });

  const [name, setName] = useState("");
  const [kind, setKind] = useState<SourceKind>("folder");
  const [location, setLocation] = useState("");
  const [intervalHours, setIntervalHours] = useState(168);
  const [scopeType, setScopeType] = useState<ScopeType>("chain");
  const [industryCode, setIndustryCode] = useState("education");
  const [chainCode, setChainCode] = useState("basic-content");
  const [purpose, setPurpose] = useState<PurposeType>("education_tutoring");
  const [attributes, setAttributes] = useState<BatchAttributes>({});
  const [preview, setPreview] = useState<SourcePreview | null>(null);

  const options = optionsQuery.data;
  const industry = options?.industries.find((item) => item.code === industryCode);
  const fields = options?.attribute_fields[purpose] ?? [];

  useEffect(() => {
    if (!options) return;
    setAttributes(buildDefaultAttributes(purpose, options));
  }, [options, purpose]);

  const payload: SourceFeedPayload = {
    name: name.trim(),
    kind,
    location: location.trim(),
    scope_type: scopeType,
    industry_code: industryCode,
    chain_code: chainCode,
    enterprise_id: scopeType === "enterprise" ? "demo-education" : null,
    purpose,
    attributes,
    interval_hours: intervalHours,
    enabled: true,
  };

  const previewMutation = useMutation({
    mutationFn: () => api.previewSource(payload),
    onSuccess: (result) => {
      setPreview(result);
      if (!result.ok) showToast(result.message, "error");
    },
    onError: (error) => showToast(getErrorMessage(error), "error"),
  });

  const createMutation = useMutation({
    mutationFn: () => api.createSource(payload),
    onSuccess: () => {
      showToast("数据源已创建，可以在列表里点「立即同步」跑第一次", "success");
      onCreated();
    },
    onError: (error) => showToast(getErrorMessage(error), "error"),
  });

  const ready = Boolean(name.trim() && location.trim() && chainCode);

  return (
    <section className="panel p-5">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h2 className="text-[14px] font-medium">新建数据源</h2>
          <p className="mt-1 text-[12px] leading-5 text-muted">
            归属会跟着每一批同步来的资料一起走。不填归属，处理时匹配不到模板，交付时也分不了类。
          </p>
        </div>
        <button type="button" className="button-quiet" onClick={onClose} aria-label="关闭">
          <X size={16} />
        </button>
      </div>

      <div className="mt-4 grid gap-4 sm:grid-cols-2">
        <label htmlFor="feed-name">
          <span className="field-label">名称</span>
          <input
            id="feed-name"
            className="field"
            value={name}
            placeholder="例如：教材共享盘 · 初中数学"
            onChange={(event) => setName(event.target.value)}
          />
        </label>

        <label htmlFor="feed-kind">
          <span className="field-label">来源类型</span>
          <select
            id="feed-kind"
            className="field"
            value={kind}
            onChange={(event) => setKind(event.target.value as SourceKind)}
          >
            <option value="folder">文件夹同步（服务端可访问的目录）</option>
            <option value="url">远程清单（每行一个文件地址）</option>
          </select>
        </label>

        <label htmlFor="feed-location" className="sm:col-span-2">
          <span className="field-label">{kind === "folder" ? "目录路径" : "清单地址"}</span>
          <input
            id="feed-location"
            className="field font-mono text-[12px]"
            value={location}
            placeholder={
              kind === "folder"
                ? "/Volumes/共享盘/教材/数学"
                : "https://example.com/resources/index.txt"
            }
            onChange={(event) => {
              setLocation(event.target.value);
              setPreview(null);
            }}
          />
          <span className="mt-1 block text-[11px] leading-5 text-faint">
            {kind === "folder"
              ? "目录要能被这台服务器读到（共享盘请先挂载）。隐藏文件和不支持的格式会自动跳过并记录下来。"
              : "清单里用「文件名<TAB>地址」或只写地址；以 # 开头的行当作注释。"}
          </span>
        </label>

        <label htmlFor="feed-interval">
          <span className="field-label">检查周期</span>
          <select
            id="feed-interval"
            className="field"
            value={intervalHours}
            onChange={(event) => setIntervalHours(Number(event.target.value))}
          >
            {INTERVALS.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </select>
        </label>

        <label htmlFor="feed-scope">
          <span className="field-label">知识归属</span>
          <select
            id="feed-scope"
            className="field"
            value={scopeType}
            onChange={(event) => setScopeType(event.target.value as ScopeType)}
          >
            {options?.scopes.map((scope) => (
              <option key={scope.value} value={scope.value}>
                {scope.label}
              </option>
            ))}
          </select>
        </label>

        <label htmlFor="feed-industry">
          <span className="field-label">所属行业</span>
          <select
            id="feed-industry"
            className="field"
            value={industryCode}
            onChange={(event) => {
              const code = event.target.value;
              const next = options?.industries.find((item) => item.code === code);
              setIndustryCode(code);
              setChainCode(next?.chains[0]?.code ?? "");
              setPurpose(purposeByIndustry[code] ?? "general");
            }}
          >
            {options?.industries.map((item) => (
              <option key={item.code} value={item.code}>
                {item.name}
              </option>
            ))}
          </select>
        </label>

        <label htmlFor="feed-chain">
          <span className="field-label">产业环节</span>
          <select
            id="feed-chain"
            className="field"
            value={chainCode}
            onChange={(event) => setChainCode(event.target.value)}
          >
            {industry?.chains.map((chain) => (
              <option key={chain.code} value={chain.code}>
                {chain.name}
              </option>
            ))}
          </select>
        </label>

        <label htmlFor="feed-purpose">
          <span className="field-label">资料用途</span>
          <select
            id="feed-purpose"
            className="field"
            value={purpose}
            onChange={(event) => setPurpose(event.target.value as PurposeType)}
          >
            {options?.purposes.map((item) => (
              <option key={item.code} value={item.code}>
                {item.name}
              </option>
            ))}
          </select>
        </label>

        {fields.map((field) => (
          <AttributeInput
            key={field.key}
            field={field}
            idPrefix="feed-attribute"
            value={String(attributes[field.key] ?? "")}
            onChange={(value) => setAttributes({ ...attributes, [field.key]: value })}
          />
        ))}
      </div>

      <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-line pt-4">
        <button
          type="button"
          className="button-secondary"
          disabled={!location.trim() || previewMutation.isPending}
          onClick={() => previewMutation.mutate()}
        >
          试扫一次
        </button>
        <button
          type="button"
          className="button-primary"
          disabled={!ready || createMutation.isPending}
          onClick={() => createMutation.mutate()}
        >
          保存数据源
        </button>
        <span className="text-[11px] text-faint">试扫只读，不会建数据源，也不会写入任何资料。</span>
      </div>

      {preview && (
        <div className="mt-3 rounded-[9px] border border-line bg-canvas/60 p-3">
          <p className={`text-[12px] ${preview.ok ? "text-ink" : "text-danger"}`}>
            {preview.message}
          </p>
          {preview.files.length > 0 && (
            <ul className="mt-2 space-y-1 text-[11px] leading-5 text-muted">
              {preview.files.slice(0, 5).map((file) => (
                <li key={file.path}>
                  {file.path}
                  <span className="text-faint"> · {Math.round(file.size / 1024)} KB</span>
                </li>
              ))}
              {preview.total > 5 && <li className="text-faint">还有 {preview.total - 5} 份…</li>}
            </ul>
          )}
          {preview.skipped.length > 0 && (
            <ul className="mt-2 space-y-1 text-[11px] leading-5 text-faint">
              {preview.skipped.slice(0, 5).map((item) => (
                <li key={item.path}>
                  跳过 {item.path}（{item.reason}）
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}
