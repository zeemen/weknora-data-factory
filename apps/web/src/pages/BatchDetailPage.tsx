import {
  ArrowLeft,
  ArrowUUpLeft,
  ArrowsClockwise,
  Check,
  CheckCircle,
  Clock,
  Database,
  FileText,
  LinkSimple,
  SealCheck,
  ShareNetwork,
  Warning,
  X,
} from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { ErrorState, PageSkeleton } from "../components/Feedback";
import { PlainBadge, StatusBadge } from "../components/StatusBadge";
import { useToast } from "../components/Toast";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import {
  engineLabels,
  formatBytes,
  formatDate,
  formatTimecode,
  getErrorMessage,
  scopeLabels,
  statusMeta,
  truncate,
  unitAsr,
  unitEntities,
  unitOcrConfidence,
  unitOcrEngine,
  unitSourceLabel,
  unitSummary,
  unitTopics,
  unitTypeLabels,
  unitVision,
} from "../lib/format";
import type { BatchDetail, QualityIssue } from "../lib/types";

type TabKey = "issues" | "units" | "relations" | "sources" | "deliveries";

const entityLabels: Record<string, string> = {
  dynasty: "朝代",
  region: "地域",
  venue: "场馆",
  person: "人物",
  artifact: "展品",
  event: "事件",
  subject: "学科",
  grade: "年级",
  publisher: "出版社",
  semester: "学期",
  knowledge_point: "知识点",
};

const tabs: { key: TabKey; label: string }[] = [
  { key: "issues", label: "待确认" },
  { key: "units", label: "知识内容" },
  { key: "relations", label: "知识关系" },
  { key: "sources", label: "来源文件" },
  { key: "deliveries", label: "交付记录" },
];

/** 任务阶段说人话：用户在等待时最想知道「现在卡在哪一步」。 */
const jobStageLabels: Record<string, string> = {
  starting: "正在准备",
  parsing: "正在解析资料并切分知识片段",
  enriching: "正在补全标题、摘要与知识关系",
  finalizing: "正在汇总检查结果",
  retrying: "等待自动重试",
  requeued: "任务已重新排队",
  done: "处理完成",
  failed: "处理已停止",
};

const attributeKeys = [
  "province",
  "grade",
  "subject",
  "publisher",
  "edition",
  "semester",
  "venue_type",
  "venue_name",
  "region",
  "culture_theme",
  "audience",
  "language",
];

function attributesFor(batch: BatchDetail) {
  return attributeKeys
    .map((key) => {
      const value = batch.attributes[key];
      return value === undefined || value === "" ? null : { key, value: String(value) };
    })
    .filter((item): item is { key: string; value: string } => Boolean(item));
}

function IssueCard({
  issue,
  busy,
  readOnly,
  onUpdate,
}: {
  issue: QualityIssue;
  busy: boolean;
  readOnly: boolean;
  onUpdate: (status: QualityIssue["status"]) => void;
}) {
  const isOpen = issue.status === "open";
  return (
    <article className="border-b border-line py-4 last:border-b-0">
      <div className="flex items-start gap-3">
        <span
          className={`mt-0.5 grid size-8 shrink-0 place-items-center rounded-full ${
            issue.severity === "error"
              ? "bg-danger-soft text-danger"
              : "bg-warning-soft text-warning"
          }`}
        >
          {issue.severity === "error" ? <Warning size={16} /> : <Clock size={16} />}
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-[13px] font-medium">{issue.title}</h3>
            {!isOpen && (
              <PlainBadge tone={issue.status === "resolved" ? "success" : "neutral"}>
                {issue.status === "resolved" ? "已确认" : "暂不处理"}
              </PlainBadge>
            )}
          </div>
          <p className="mt-1 text-[12px] leading-5 text-muted">{issue.detail}</p>
          {issue.suggestion && (
            <p className="mt-1.5 text-[11px] leading-5 text-faint">建议：{issue.suggestion}</p>
          )}
          {!isOpen && issue.resolved_by_name && (
            <p className="mt-1 text-[11px] text-faint">由 {issue.resolved_by_name} 处理</p>
          )}
          {isOpen && readOnly && (
            <p className="mt-2 text-[11px] text-faint">
              当前角色可以查看，但确认问题需要「审核」或「管理员」权限。
            </p>
          )}
          {isOpen && !readOnly ? (
            <div className="mt-3 flex flex-wrap gap-2">
              <button
                type="button"
                className="button-secondary min-h-8 px-3 py-1 text-[11px]"
                onClick={() => onUpdate("resolved")}
                disabled={busy}
              >
                <Check size={13} />
                已检查，确认
              </button>
              <button
                type="button"
                className="button-quiet min-h-8 px-2 text-[11px]"
                onClick={() => onUpdate("ignored")}
                disabled={busy}
              >
                暂不处理
              </button>
            </div>
          ) : null}
          {!isOpen && !readOnly && (
            <button
              type="button"
              className="button-quiet mt-2 px-0 text-[11px]"
              onClick={() => onUpdate("open")}
              disabled={busy}
            >
              重新打开
            </button>
          )}
        </div>
      </div>
    </article>
  );
}

export function BatchDetailPage() {
  const { batchId = "" } = useParams();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { can } = useAuth();
  const canWrite = can("batch:write");
  const canReview = can("review");
  const canDeliverByRole = can("deliver");
  const [searchParams, setSearchParams] = useSearchParams();
  const [unitSearch, setUnitSearch] = useState("");
  const [pendingRevoke, setPendingRevoke] = useState<string | null>(null);

  // 页签写进 URL：链接可分享，浏览器后退也能回到上一个页签。
  const requestedTab = searchParams.get("tab");
  const tab: TabKey = tabs.some((item) => item.key === requestedTab)
    ? (requestedTab as TabKey)
    : "issues";
  const setTab = (next: TabKey) => {
    const params = new URLSearchParams(searchParams);
    params.set("tab", next);
    setSearchParams(params, { replace: true });
  };

  const batchQuery = useQuery({
    queryKey: ["batch", batchId],
    queryFn: () => api.getBatch(batchId),
    enabled: Boolean(batchId),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status && ["processing", "delivering"].includes(status) ? 1600 : false;
    },
  });
  const weknoraQuery = useQuery({
    queryKey: ["weknora-status"],
    queryFn: api.getWeKnoraStatus,
  });

  const issueMutation = useMutation({
    mutationFn: ({ issueId, status }: { issueId: string; status: QualityIssue["status"] }) =>
      api.updateIssue(issueId, status),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["batch", batchId] });
      queryClient.invalidateQueries({ queryKey: ["batches"] });
    },
    onError: (error) => showToast(getErrorMessage(error), "error"),
  });

  const relationMutation = useMutation({
    mutationFn: ({
      relationId,
      status,
    }: {
      relationId: string;
      status: "accepted" | "rejected";
    }) => api.updateRelation(relationId, status),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["batch", batchId] });
      showToast("知识关系状态已更新。", "success");
    },
    onError: (error) => showToast(getErrorMessage(error), "error"),
  });

  const processMutation = useMutation({
    mutationFn: () => api.processBatch(batchId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["batch", batchId] });
      showToast("已重新开始处理。", "success");
    },
    onError: (error) => showToast(getErrorMessage(error), "error"),
  });

  const deliveryMutation = useMutation({
    mutationFn: () => {
      const mockMode = weknoraQuery.data?.mock_mode ?? true;
      const kbId = weknoraQuery.data?.default_kb_id || "knowledge-hub-demo";
      const kbName = mockMode ? "演示知识库" : "WeKnora 知识库";
      return api.deliverBatch(batchId, kbId, kbName);
    },
    onSuccess: (delivery) => {
      queryClient.invalidateQueries({ queryKey: ["batch", batchId] });
      queryClient.invalidateQueries({ queryKey: ["batches"] });
      queryClient.invalidateQueries({ queryKey: ["deliveries"] });
      showToast(delivery.message || "知识内容已导入。", delivery.status === "completed" ? "success" : "error");
    },
    onError: (error) => showToast(getErrorMessage(error), "error"),
  });

  const revokeMutation = useMutation({
    mutationFn: (deliveryId: string) => api.revokeDelivery(deliveryId),
    onSuccess: (delivery) => {
      queryClient.invalidateQueries({ queryKey: ["batch", batchId] });
      queryClient.invalidateQueries({ queryKey: ["batches"] });
      queryClient.invalidateQueries({ queryKey: ["deliveries"] });
      showToast(delivery.revoke_message || "已撤销这次导入。", "success");
    },
    onError: (error) => showToast(getErrorMessage(error), "error"),
  });

  const batch = batchQuery.data;
  const filteredUnits = useMemo(() => {
    if (!batch) return [];
    const keyword = unitSearch.trim().toLowerCase();
    if (!keyword) return batch.units;
    return batch.units.filter(
      (unit) =>
        unit.title.toLowerCase().includes(keyword) ||
        unit.content.toLowerCase().includes(keyword),
    );
  }, [batch, unitSearch]);

  if (batchQuery.isLoading) return <PageSkeleton rows={5} />;
  if (batchQuery.isError || !batch) {
    return <ErrorState message={getErrorMessage(batchQuery.error)} onRetry={() => batchQuery.refetch()} />;
  }

  const openIssues = batch.issues.filter((issue) => issue.status === "open");
  const canDeliver = batch.status === "ready" && openIssues.length === 0;
  const processing = batch.status === "processing" || batch.status === "delivering";
  const attributes = attributesFor(batch);
  // 段落级增量：另外那部分知识是沿用的旧片段，界面要说明它们没有消失。
  const reusedUnits = batch.reused_units ?? 0;
  const staleUnits = batch.stale_units ?? 0;

  // 处理中的提示统一由任务状态驱动：真进度比「读取—清洗—检查」的静态装饰可靠。
  const processingTitle =
    batch.status === "delivering"
      ? "正在写入 WeKnora"
      : batch.job?.status === "queued"
        ? "排队中，等待开始"
        : (batch.job?.stage && jobStageLabels[batch.job.stage]) || "正在读取和处理资料";
  const processingHint =
    batch.job && batch.job.attempts > 1
      ? `第 ${batch.job.attempts} 次尝试，失败会自动重试。页面会自动更新。`
      : "页面会自动更新，不需要停留在当前页面。";

  const primaryAction = () => {
    if (batch.status === "failed" || batch.status === "draft") {
      processMutation.mutate();
    } else if (canDeliver) {
      deliveryMutation.mutate();
    }
  };

  const primaryLabel =
    batch.status === "processing"
      ? "AI 正在处理"
      : batch.status === "delivering"
        ? "正在导入知识库"
        : batch.status === "delivered"
          ? "已导入知识库"
          : batch.status === "failed"
            ? "重新处理"
            : batch.status === "draft"
              ? "开始 AI 处理"
              : canDeliver
                ? "确认并导入 WeKnora"
                : "请先处理待确认项";

  // 主按钮一步可能做两件事：被处理时缺 batch:write，可交付时缺 deliver。
  const actionNeedsDeliver = canDeliver;
  const missingPermission = actionNeedsDeliver ? !canDeliverByRole : !canWrite;
  const permissionHint = actionNeedsDeliver
    ? "当前角色没有导入知识库的权限，请联系管理员调整角色。"
    : "当前角色没有发起处理的权限，请联系管理员调整角色。";

  const actionDisabled =
    processing ||
    batch.status === "delivered" ||
    deliveryMutation.isPending ||
    processMutation.isPending ||
    missingPermission ||
    (!canDeliver && !["failed", "draft"].includes(batch.status));

  return (
    <div className="space-y-6">
      <div>
        <Link
          to="/tasks"
          className="inline-flex items-center gap-1.5 text-[12px] text-muted hover:text-ink"
        >
          <ArrowLeft size={14} />
          返回数据任务
        </Link>
        <div className="mt-3 flex flex-col gap-4 md:flex-row md:items-start md:justify-between">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge status={batch.status} />
              <PlainBadge>{scopeLabels[batch.scope_type]}</PlainBadge>
              <PlainBadge>{batch.industry_name}</PlainBadge>
              {batch.enterprise_name && <PlainBadge>{batch.enterprise_name}</PlainBadge>}
              {batch.total_units > 0 && (
                <PlainBadge tone={batch.engine === "llm" ? "progress" : "neutral"}>
                  {engineLabels[batch.engine] ?? batch.engine}
                </PlainBadge>
              )}
            </div>
            <h1 className="mt-2.5 text-[22px] font-medium tracking-[-0.025em] md:text-[26px]">
              {batch.name}
            </h1>
            <p className="mt-1 text-[12px] text-muted">
              {formatDate(batch.created_at, true)} · {batch.template_name} ·{" "}
              {statusMeta[batch.status].hint}
            </p>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {batch.status !== "draft" && batch.status !== "processing" && (
              <button
                type="button"
                className="button-secondary"
                onClick={() => processMutation.mutate()}
                disabled={processing || processMutation.isPending || !canWrite}
              >
                <ArrowsClockwise size={16} />
                重新处理
              </button>
            )}
            <button
              type="button"
              className="button-primary"
              onClick={primaryAction}
              disabled={actionDisabled}
            >
              {processing && (
                <span className="size-3.5 animate-spin rounded-full border-2 border-white/35 border-t-white" />
              )}
              {!processing && batch.status === "delivered" && <SealCheck size={16} />}
              {primaryLabel}
            </button>
          </div>
        </div>
      </div>

      {missingPermission && batch.status !== "delivered" && (
        <div className="rounded-[10px] border border-line bg-surface px-4 py-2.5 text-[12px] leading-5 text-muted">
          {permissionHint}
        </div>
      )}

      {batch.status === "failed" && batch.error_message && (
        <div className="rounded-[10px] border border-danger/25 bg-danger-soft px-4 py-3 text-[12px] leading-5 text-danger">
          <strong className="font-medium">处理没有完成：</strong> {batch.error_message}
          {batch.job && batch.job.attempts > 0 && (
            <span className="ml-1 text-danger/75">
              （已自动尝试 {batch.job.attempts} 次）
            </span>
          )}
        </div>
      )}

      {processing && (
        <div className="panel px-5 py-4">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-center gap-3">
              <span className="relative grid size-9 place-items-center rounded-full bg-accent-soft text-accent">
                <span className="size-2 animate-ping rounded-full bg-accent/50" aria-hidden="true" />
                <span className="absolute size-2 rounded-full bg-accent" aria-hidden="true" />
              </span>
              <div>
                <p className="text-[13px] font-medium">{processingTitle}</p>
                <p className="mt-0.5 text-[11px] text-muted">{processingHint}</p>
              </div>
            </div>
            {batch.status === "processing" && batch.job && (
              <span className="shrink-0 text-[12px] tabular-nums text-muted">
                {batch.job.status === "queued" ? "排队中" : `${batch.job.progress}%`}
              </span>
            )}
          </div>
          {batch.status === "processing" && batch.job && (
            <div className="mt-3 h-1 overflow-hidden rounded-full bg-canvas">
              <div
                className="h-full rounded-full bg-accent transition-[width] duration-700"
                style={{ width: `${batch.job.progress}%` }}
              />
            </div>
          )}
        </div>
      )}

      <div className="grid grid-cols-2 gap-2.5 md:grid-cols-4">
        {[
          { label: "资料", value: batch.total_assets, suffix: "份" },
          { label: "知识片段", value: batch.total_units, suffix: "个" },
          { label: "待确认问题", value: openIssues.length, suffix: "项" },
          { label: "知识关系", value: batch.relations.length, suffix: "条" },
        ].map((metric) => (
          <div key={metric.label} className="rounded-[11px] border border-line bg-surface px-4 py-3">
            <p className="text-[11px] text-muted">{metric.label}</p>
            <p className="mt-1 text-[22px] font-medium tracking-[-0.03em]">
              {metric.value}
              <span className="ml-1 text-[11px] font-normal text-faint">{metric.suffix}</span>
            </p>
          </div>
        ))}
      </div>

      <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_290px]">
        <section className="panel min-w-0 overflow-hidden">
          <div className="flex gap-1 overflow-x-auto border-b border-line px-3 py-2">
            {tabs.map((item) => {
              const counts =
                item.key === "issues"
                  ? openIssues.length
                  : item.key === "units"
                    ? batch.units.length
                    : item.key === "relations"
                      ? batch.relations.length
                      : item.key === "deliveries"
                        ? batch.deliveries.length
                        : batch.assets.length;
              return (
                <button
                  key={item.key}
                  type="button"
                  className={`shrink-0 rounded-md px-3 py-1.5 text-[12px] transition-colors ${
                    tab === item.key
                      ? "bg-accent-soft font-medium text-accent-strong"
                      : "text-muted hover:bg-canvas hover:text-ink"
                  }`}
                  onClick={() => setTab(item.key)}
                  aria-pressed={tab === item.key}
                >
                  {item.label}
                  {counts > 0 && <span className="ml-1.5 text-[10px] opacity-60">{counts}</span>}
                </button>
              );
            })}
          </div>

          <div className="px-5 py-2 md:px-6">
            {tab === "issues" && (
              <div>
                {batch.issues.length ? (
                  batch.issues.map((issue) => (
                    <IssueCard
                      key={issue.id}
                      issue={issue}
                      busy={issueMutation.isPending}
                      readOnly={!canReview}
                      onUpdate={(status) =>
                        issueMutation.mutate({ issueId: issue.id, status })
                      }
                    />
                  ))
                ) : (
                  <div className="flex flex-col items-center py-12 text-center">
                    <span className="grid size-11 place-items-center rounded-full bg-success-soft text-success">
                      <CheckCircle size={22} />
                    </span>
                    <h3 className="mt-3 text-[14px] font-medium">没有待确认问题</h3>
                    <p className="mt-1 text-[12px] text-muted">
                      处理结果已通过自动检查，可以导入知识库。
                    </p>
                  </div>
                )}
              </div>
            )}

            {tab === "units" && (
              <div>
                <div className="flex flex-col gap-2 border-b border-line py-3 sm:flex-row sm:items-center sm:justify-between">
                  <p className="text-[11px] text-muted">
                    {reusedUnits > 0
                      ? `另有 ${reusedUnits} 段内容与上次一致，已直接沿用，本次没有重复处理。`
                      : batch.engine === "llm"
                        ? "标题、摘要与主题由大模型判断，正文仍是原文切片，Agent 可据此引用原文。"
                        : "每个片段保留来源位置，Agent 可以据此引用原文。"}
                  </p>
                  <input
                    className="field min-h-8 w-full py-1 text-[11px] sm:w-52"
                    placeholder="搜索知识内容"
                    value={unitSearch}
                    onChange={(event) => setUnitSearch(event.target.value)}
                  />
                </div>
                {filteredUnits.length ? (
                  filteredUnits.map((unit) => {
                    const summary = unitSummary(unit);
                    const topics = unitTopics(unit);
                    const entities = unitEntities(unit);
                    const ocrConfidence = unitOcrConfidence(unit);
                    const ocrEngine = unitOcrEngine(unit);
                    const asrMeta = unitAsr(unit);
                    const visionMeta = unitVision(unit);
                    return (
                      <details
                        key={unit.id}
                        className="group border-b border-line py-3.5 last:border-b-0"
                      >
                        <summary className="flex cursor-pointer list-none items-start gap-3 [&::-webkit-details-marker]:hidden">
                          <span className="mt-0.5 grid size-7 shrink-0 place-items-center rounded-md bg-canvas text-muted">
                            <FileText size={14} />
                          </span>
                          <span className="min-w-0 flex-1">
                            <span className="flex flex-wrap items-center gap-2">
                              <span className="text-[13px] font-medium">{unit.title}</span>
                              <PlainBadge>
                                {unitTypeLabels[unit.unit_type] ?? unit.unit_type}
                              </PlainBadge>
                              {unit.status === "superseded" && (
                                <span
                                  className="rounded-full border border-line px-2 py-0.5 text-[10px] text-faint"
                                  title="源文件更新后，这段内容已被新版本取代，不再导入知识库。原内容保留在这里供查阅。"
                                >
                                  已被取代
                                </span>
                              )}
                              {ocrEngine && (
                                <span
                                  className="rounded-full border border-line px-2 py-0.5 text-[10px] text-muted"
                                  title={
                                    ocrConfidence !== null
                                      ? `${unitSourceLabel(unit)}，平均置信度 ${Math.round(ocrConfidence * 100)}%`
                                      : `${unitSourceLabel(unit)}：正文由云端模型按版面重排，没有逐行置信度，重要内容建议对照原件抽查`
                                  }
                                >
                                  {unitSourceLabel(unit) || "图片识别"}
                                </span>
                              )}
                              {asrMeta && (
                                <span
                                  className="rounded-full border border-line px-2 py-0.5 text-[10px] text-muted"
                                  title={`语音转写${asrMeta.model ? ` · Whisper ${asrMeta.model}` : ""}，平均置信度 ${Math.round(asrMeta.confidence * 100)}%`}
                                >
                                  语音转写
                                  {asrMeta.start !== null && asrMeta.end !== null
                                    ? ` ${formatTimecode(asrMeta.start)}–${formatTimecode(asrMeta.end)}`
                                    : ""}
                                </span>
                              )}
                              {visionMeta && (
                                <span
                                  className="rounded-full border border-line px-2 py-0.5 text-[10px] text-muted"
                                  title={`画面理解 · ${visionMeta.model || "视觉模型"}：${visionMeta.description}`}
                                >
                                  画面理解
                                </span>
                              )}
                            </span>
                            <span className="mt-1 block truncate text-[11px] text-muted">
                              {summary || truncate(unit.content.replace(/\n/g, " "), 110)}
                            </span>
                          </span>
                          <span className="shrink-0 text-[10px] text-faint">{unit.confidence}%</span>
                        </summary>
                        <div className="ml-10 mt-3 rounded-[9px] bg-canvas/70 p-3.5">
                          {visionMeta && ocrEngine && (
                            <p className="mb-2.5 border-l-2 border-line pl-2.5 text-[11px] leading-relaxed text-muted">
                              <span className="font-medium">画面理解（{visionMeta.model || "视觉模型"}生成，需核对）：</span>
                              {visionMeta.description}
                            </p>
                          )}
                          {(topics.length > 0 || entities.length > 0) && (
                            <div className="mb-2.5 flex flex-wrap gap-1.5">
                              {topics.map((topic) => (
                                <span
                                  key={`topic-${topic}`}
                                  className="rounded-full border border-line bg-surface px-2 py-0.5 text-[10px] text-muted"
                                >
                                  {topic}
                                </span>
                              ))}
                              {entities.map((entity) => (
                                <span
                                  key={`entity-${entity.key}`}
                                  className="rounded-full border border-line bg-surface px-2 py-0.5 text-[10px] text-muted"
                                >
                                  {entityLabels[entity.key] ?? entity.key} · {entity.value}
                                </span>
                              ))}
                            </div>
                          )}
                          <p className="whitespace-pre-wrap text-[12px] leading-6 text-ink/90">
                            {unit.content}
                          </p>
                          <p className="mt-3 border-t border-line pt-2 text-[10px] text-faint">
                            来源：{unit.asset_name} · {unit.source_locator}
                          </p>
                        </div>
                      </details>
                    );
                  })
                ) : (
                  <p className="py-12 text-center text-[12px] text-muted">
                    {batch.units.length ? "没有匹配的知识内容。" : "还没有生成知识内容。"}
                  </p>
                )}
              </div>
            )}

            {tab === "relations" && (
              <div>
                <div className="border-b border-line py-3 text-[11px] leading-5 text-muted">
                  {batch.engine === "llm"
                    ? "关系由大模型在片段之间发现，每条都要带两端原文证据；证据对不上原文的会自动降权。"
                    : "关系由内容和分类共同发现，每条关系都必须展示两端原文证据。"}
                </div>
                {batch.relations.length ? (
                  batch.relations.map((relation) => (
                    <article key={relation.id} className="border-b border-line py-4 last:border-b-0">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <ShareNetwork size={16} className="text-accent" />
                          <span className="text-[13px] font-medium">{relation.label}</span>
                        </div>
                        <PlainBadge
                          tone={
                            relation.status === "accepted"
                              ? "success"
                              : relation.status === "rejected"
                                ? "neutral"
                                : "warning"
                          }
                        >
                          {relation.status === "accepted"
                            ? "已采用"
                            : relation.status === "rejected"
                              ? "已驳回"
                              : "待确认"}
                        </PlainBadge>
                      </div>
                      <div className="mt-3 grid gap-2 sm:grid-cols-2">
                        {[
                          { title: relation.source_title, evidence: relation.evidence_source },
                          { title: relation.target_title, evidence: relation.evidence_target },
                        ].map((side, index) => (
                          <div key={index} className="rounded-[8px] bg-canvas/70 p-3">
                            <p className="text-[11px] font-medium">{side.title}</p>
                            <p className="mt-1 text-[11px] leading-5 text-muted">
                              {side.evidence}
                            </p>
                          </div>
                        ))}
                      </div>
                      {relation.status === "suggested" && !canReview && (
                        <p className="mt-3 text-[11px] text-faint">
                          采用或驳回关系需要「审核」或「管理员」权限。
                        </p>
                      )}
                      {relation.status === "suggested" && canReview && (
                        <div className="mt-3 flex gap-2">
                          <button
                            type="button"
                            className="button-secondary min-h-8 px-3 py-1 text-[11px]"
                            onClick={() =>
                              relationMutation.mutate({
                                relationId: relation.id,
                                status: "accepted",
                              })
                            }
                            disabled={relationMutation.isPending}
                          >
                            <Check size={13} />
                            采用关系
                          </button>
                          <button
                            type="button"
                            className="button-quiet min-h-8 text-[11px]"
                            onClick={() =>
                              relationMutation.mutate({
                                relationId: relation.id,
                                status: "rejected",
                              })
                            }
                            disabled={relationMutation.isPending}
                          >
                            <X size={13} />
                            不采用
                          </button>
                        </div>
                      )}
                    </article>
                  ))
                ) : (
                  <div className="py-12 text-center">
                    <LinkSimple size={24} className="mx-auto text-faint" />
                    <p className="mt-2 text-[12px] text-muted">
                      当前资料还没有发现可确认的知识关系。
                    </p>
                    <p className="mt-1 text-[11px] text-faint">
                      {batch.engine === "llm"
                        ? "大模型没有找到足够可信的片段关系，宁可留空也不硬凑。"
                        : "文旅资料会基于共同人物、朝代或文化主题生成有证据的关系建议。"}
                    </p>
                  </div>
                )}
              </div>
            )}

            {tab === "sources" && (
              <div>
                {batch.assets.map((asset) => (
                  <div
                    key={asset.id}
                    className="flex flex-col gap-2 border-b border-line py-3.5 last:border-b-0 sm:flex-row sm:items-center sm:justify-between"
                  >
                    <div className="flex min-w-0 items-center gap-3">
                      <span className="grid size-8 shrink-0 place-items-center rounded-md bg-canvas text-muted">
                        <FileText size={16} />
                      </span>
                      <div className="min-w-0">
                        <p className="truncate text-[12px] font-medium">{asset.filename}</p>
                        <p className="mt-0.5 text-[10px] text-faint">
                          {formatBytes(asset.size_bytes)} · {asset.unit_count} 个片段
                        </p>
                      </div>
                    </div>
                    <div className="flex items-center gap-2">
                      {asset.error_message && (
                        <span className="max-w-xs truncate text-[10px] text-danger">
                          {asset.error_message}
                        </span>
                      )}
                      <PlainBadge
                        tone={
                          asset.status === "processed"
                            ? "success"
                            : asset.status === "needs_attention"
                              ? "warning"
                              : asset.status === "unchanged"
                                ? "neutral"
                                : "neutral"
                        }
                      >
                        {asset.status === "processed"
                          ? "已处理"
                          : asset.status === "needs_attention"
                            ? "需检查"
                            : asset.status === "unchanged"
                              ? "内容未变"
                              : "等待处理"}
                      </PlainBadge>
                    </div>
                  </div>
                ))}
              </div>
            )}

            {tab === "deliveries" && (
              <div>
                {batch.deliveries.length ? (
                  batch.deliveries.map((delivery) => (
                    <div key={delivery.id} className="border-b border-line py-4 last:border-b-0">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <Database size={16} className="text-accent" />
                          <p className="text-[12px] font-medium">{delivery.target_kb_name}</p>
                          <PlainBadge tone={delivery.mode === "mock" ? "warning" : "neutral"}>
                            {delivery.mode === "mock" ? "演示交付" : "WeKnora"}
                          </PlainBadge>
                          {delivery.revoked_at ? (
                            <PlainBadge tone="neutral">已撤销</PlainBadge>
                          ) : (
                            <PlainBadge
                              tone={delivery.status === "completed" ? "success" : "danger"}
                            >
                              {delivery.status === "completed" ? "已完成" : "失败"}
                            </PlainBadge>
                          )}
                        </div>
                        {canDeliverByRole &&
                          delivery.status === "completed" &&
                          !delivery.revoked_at &&
                          (pendingRevoke === delivery.id ? (
                            <span className="flex items-center gap-2">
                              <button
                                type="button"
                                className="button-quiet text-danger"
                                disabled={revokeMutation.isPending}
                                onClick={() => {
                                  revokeMutation.mutate(delivery.id);
                                  setPendingRevoke(null);
                                }}
                              >
                                <Check size={13} />
                                确认撤回
                              </button>
                              <button
                                type="button"
                                className="button-quiet"
                                onClick={() => setPendingRevoke(null)}
                              >
                                取消
                              </button>
                            </span>
                          ) : (
                            <button
                              type="button"
                              className="button-quiet"
                              onClick={() => setPendingRevoke(delivery.id)}
                            >
                              <ArrowUUpLeft size={13} />
                              撤销这次导入
                            </button>
                          ))}
                      </div>
                      <p className="mt-1.5 text-[11px] leading-5 text-muted">{delivery.message}</p>
                      <p className="mt-1 text-[10px] text-faint">
                        {formatDate(delivery.created_at, true)} · 目标库 {delivery.target_kb_id}
                        {delivery.created_by_name ? ` · ${delivery.created_by_name} 导入` : ""}
                      </p>
                      {delivery.revoked_at && (
                        <p className="mt-1 text-[10px] text-faint">
                          {formatDate(delivery.revoked_at, true)} 由{" "}
                          {delivery.revoked_by_name || "成员"} 撤回
                          {delivery.revoke_message ? ` · ${delivery.revoke_message}` : ""}
                        </p>
                      )}
                    </div>
                  ))
                ) : (
                  <div className="py-12 text-center text-[12px] text-muted">
                    这个批次还没有导入记录。
                  </div>
                )}
              </div>
            )}
          </div>
        </section>

        <aside className="space-y-4 lg:sticky lg:top-24">
          <div className="panel p-5">
            <p className="eyebrow">知识归属</p>
            <h2 className="mt-2 text-[14px] font-medium">
              {scopeLabels[batch.scope_type]} · {batch.industry_name}
            </h2>
            <p className="mt-1 text-[11px] leading-5 text-muted">{batch.chain_name}</p>
            {batch.enterprise_name && (
              <p className="mt-1 text-[11px] text-muted">{batch.enterprise_name}</p>
            )}
            {batch.source_feed_name && (
              <p className="mt-2 border-t border-line pt-2 text-[11px] text-muted">
                来自数据源{" "}
                <Link to="/sources" className="text-accent hover:underline">
                  {batch.source_feed_name}
                </Link>
                <span className="mt-0.5 block text-[10px] text-faint">
                  这一批只包含同步时新增或改动过的资料
                </span>
              </p>
            )}
            <div className="mt-4 flex flex-wrap gap-1.5 border-t border-line pt-3.5">
              {attributes.length ? (
                attributes.map((item) => (
                  <span
                    key={item.key}
                    className="rounded-full bg-canvas px-2 py-1 text-[10px] text-muted"
                  >
                    {item.value}
                  </span>
                ))
              ) : (
                <span className="text-[11px] text-faint">没有补充分类属性</span>
              )}
            </div>
          </div>

          <div className="panel p-5">
            <div className="flex items-center justify-between gap-2">
              <p className="eyebrow">WeKnora 交付</p>
              <span
                className={`size-1.5 rounded-full ${
                  weknoraQuery.data?.mock_mode ? "bg-warning" : "bg-success"
                }`}
              />
            </div>
            <p className="mt-2 text-[13px] font-medium">
              {weknoraQuery.data?.mode_label ?? "正在检查连接"}
            </p>
            <p className="mt-1 text-[11px] leading-5 text-muted">
              {weknoraQuery.data?.mock_mode
                ? "开发环境不会写入真实知识库，处理结果和交付记录仍会完整保留。"
                : "将使用 WeKnora 官方 API 导入已确认的知识内容。"}
            </p>
          </div>

          <div className="rounded-[var(--radius-card)] border border-line bg-surface p-5">
            <p className="eyebrow">处理记录</p>
            <dl className="mt-3 space-y-2.5 text-[11px]">
              <div className="flex justify-between gap-3">
                <dt className="text-muted">创建时间</dt>
                <dd>{formatDate(batch.created_at, true)}</dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-muted">最后更新</dt>
                <dd>{formatDate(batch.updated_at, true)}</dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-muted">处理模板</dt>
                <dd className="text-right">{batch.template_name}</dd>
              </div>
              {reusedUnits > 0 && (
                <div className="flex justify-between gap-3">
                  <dt className="text-muted">沿用片段</dt>
                  <dd className="text-right">
                    {reusedUnits} 段（内容未变，未重复处理）
                  </dd>
                </div>
              )}
              {staleUnits > 0 && (
                <div className="flex justify-between gap-3">
                  <dt className="text-muted">取代旧片段</dt>
                  <dd className="text-right">{staleUnits} 段</dd>
                </div>
              )}
              <div className="flex justify-between gap-3">
                <dt className="text-muted">处理引擎</dt>
                <dd className="text-right">
                  {engineLabels[batch.engine] ?? batch.engine}
                  {batch.engine_model ? ` · ${batch.engine_model}` : ""}
                </dd>
              </div>
            </dl>
            {batch.engine_note && (
              <p className="mt-3 border-t border-line pt-3 text-[11px] leading-5 text-muted">
                {batch.engine_note}
              </p>
            )}
          </div>
        </aside>
      </div>
    </div>
  );
}
