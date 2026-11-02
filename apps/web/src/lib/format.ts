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

/** 录音转写的证据：模型、语种、平均置信度与时间区间。 */
export interface AsrMeta {
  model: string;
  language: string;
  confidence: number;
  start: number | null;
  end: number | null;
}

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

/**
 * 识别这一段的引擎。云端 Unlimited-OCR 不给逐行置信度，所以不能只靠
 * `unitOcrConfidence` 判断「这段是识别出来的」—— 那样云端结果会没有徽章。
 */
export function unitOcrEngine(unit: { metadata_json?: Record<string, unknown> }): string | null {
  const value = unit.metadata_json?.ocr;
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const engine = (value as Record<string, unknown>).engine;
  return typeof engine === "string" && engine ? engine : null;
}

/** 这段文字是从录音里听出来的吗。原生资料返回 null。 */
export function unitAsr(unit: { metadata_json?: Record<string, unknown> }): AsrMeta | null {
  const value = unit.metadata_json?.asr;
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const record = value as Record<string, unknown>;
  return {
    model: typeof record.model === "string" ? record.model : "",
    language: typeof record.language === "string" ? record.language : "",
    confidence: typeof record.mean_confidence === "number" ? record.mean_confidence : 0,
    start: typeof record.start_seconds === "number" ? record.start_seconds : null,
    end: typeof record.end_seconds === "number" ? record.end_seconds : null,
  };
}

/** 音频里的位置，写成 00:12 / 1:02:05。 */
export function formatTimecode(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = total % 60;
  const pad = (value: number) => String(value).padStart(2, "0");
  return hours > 0 ? `${hours}:${pad(minutes)}:${pad(rest)}` : `${pad(minutes)}:${pad(rest)}`;
}

/**
 * 这段文字从哪里来：录音转写、视频画面识别、图片识别，还是原生文字。
 * 交付给 Agent 前，人能据此判断哪些内容需要回去核对原件。
 */
export function unitSourceLabel(unit: {
  metadata_json?: Record<string, unknown>;
  source_locator?: string;
}): string {
  if (unitAsr(unit)) return "语音转写";
  const engine = unitOcrEngine(unit);
  if (!engine) return "";
  if (unit.source_locator?.includes("视频画面")) return "视频画面";
  return engine === "unlimited-ocr" ? "云端识别" : "图片识别";
}

export interface VisionMeta {
  model: string;
  kind: string;
  confidence: number;
  description: string;
}

/** 视觉模型对整幅图的理解。描述是模型生成的，界面上要明示。 */
export function unitVision(unit: { metadata_json?: Record<string, unknown> }): VisionMeta | null {
  const value = unit.metadata_json?.vision;
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const record = value as Record<string, unknown>;
  const description = typeof record.description === "string" ? record.description : "";
  if (!description) return null;
  return {
    model: typeof record.model === "string" ? record.model : "",
    kind: typeof record.kind === "string" ? record.kind : "mixed",
    confidence: typeof record.confidence === "number" ? record.confidence : 0,
    description,
  };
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
