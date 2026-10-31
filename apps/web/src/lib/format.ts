import type { BatchStatus, ScopeType } from "./types";

export const statusMeta: Record<
  BatchStatus,
  { label: string; tone: "neutral" | "progress" | "warning" | "success" | "danger"; hint: string }
> = {
  draft: { label: "待处理", tone: "neutral", hint: "资料已添加，等待启动 AI 处理" },
  processing: { label: "处理中", tone: "progress", hint: "正在解析和整理资料" },
  pending_review: { label: "待确认", tone: "warning", hint: "AI 标出了需要检查的内容" },
  ready: { label: "可交付", tone: "success", hint: "处理完成，可以导入 WeKnora" },
  delivering: { label: "交付中", tone: "progress", hint: "正在写入 WeKnora" },
  delivered: { label: "已交付", tone: "success", hint: "知识已导入目标知识库" },
  failed: { label: "处理失败", tone: "danger", hint: "处理中断，可以查看原因后重试" },
};

export const scopeLabels: Record<ScopeType, string> = {
  industry: "行业知识",
  chain: "产业知识",
  enterprise: "企业知识",
};

export const unitTypeLabels: Record<string, string> = {
  knowledge_point: "知识点",
  question: "题目",
  artifact: "展品 / 文物",
  person: "人物",
  narrative: "讲解段落",
  service_note: "服务信息",
  section: "资料章节",
};

export const engineLabels: Record<string, string> = {
  llm: "大模型增强",
  rules: "规则抽取",
};

export function unitSummary(unit: { metadata_json?: Record<string, unknown> }): string {
  const value = unit.metadata_json?.summary;
  return typeof value === "string" ? value : "";
}

/** 这一段是图片识别出来的吗，识别平均置信度多少。原生文字层返回 null。 */
export function unitOcrConfidence(unit: {
  metadata_json?: Record<string, unknown>;
}): number | null {
  const value = unit.metadata_json?.ocr;
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const confidence = (value as Record<string, unknown>).mean_confidence;
  return typeof confidence === "number" ? confidence : null;
}

export function unitTopics(unit: { metadata_json?: Record<string, unknown> }): string[] {
  const value = unit.metadata_json?.topics;
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

export function unitEntities(
  unit: { metadata_json?: Record<string, unknown> },
): { key: string; value: string }[] {
  const value = unit.metadata_json?.entities;
  if (!value || typeof value !== "object" || Array.isArray(value)) return [];
  return Object.entries(value as Record<string, unknown>)
    .map(([key, raw]) => ({
      key,
      value: Array.isArray(raw) ? raw.filter((item) => typeof item === "string").join("、") : String(raw),
    }))
    .filter((item) => item.value && item.value !== "[object Object]")
    .slice(0, 4);
}

export function formatDate(value: string, withTime = false): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "时间未知";
  return new Intl.DateTimeFormat("zh-CN", {
    month: "short",
    day: "numeric",
    ...(withTime ? { hour: "2-digit", minute: "2-digit" } : {}),
  }).format(date);
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function truncate(value: string, length = 120): string {
  if (value.length <= length) return value;
  return `${value.slice(0, length).trim()}…`;
}

export function getErrorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "发生未知错误，请稍后重试。";
}
