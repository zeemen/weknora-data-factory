export type ScopeType = "industry" | "chain" | "enterprise";
export type PurposeType = "education_tutoring" | "tourism_guide" | "general";
export type BatchStatus =
  | "draft"
  | "processing"
  | "pending_review"
  | "ready"
  | "delivering"
  | "delivered"
  | "failed";

export interface ScopeOption {
  value: ScopeType;
  label: string;
  description: string;
  visibility: string;
}

export interface ChainOption {
  code: string;
  name: string;
}

export interface IndustryOption {
  code: string;
  name: string;
  chains: ChainOption[];
}

export interface EnterpriseOption {
  id: string;
  name: string;
  industry: string;
}

export interface PurposeOption {
  code: PurposeType;
  name: string;
  template_name: string;
  description: string;
  features: string[];
}

export interface AttributeField {
  key: string;
  label: string;
  hint?: string;
  options?: string[];
  placeholder?: string;
  required: boolean;
}

export interface CatalogOptions {
  scopes: ScopeOption[];
  industries: IndustryOption[];
  enterprises: EnterpriseOption[];
  purposes: PurposeOption[];
  attribute_fields: Record<PurposeType, AttributeField[]>;
}

export interface BatchAttributes {
  [key: string]: string | number | boolean;
}

export interface BatchSummary {
  id: string;
  name: string;
  scope_type: ScopeType;
  industry_code: string;
  industry_name: string;
  chain_code: string;
  chain_name: string;
  enterprise_id: string | null;
  enterprise_name: string | null;
  purpose: PurposeType;
  template_name: string;
  attributes: BatchAttributes;
  status: BatchStatus;
  engine: "llm" | "rules";
  engine_model: string | null;
  engine_note: string | null;
  total_assets: number;
  total_units: number;
  /** 段落级增量：本次沿用了多少未变化片段。 */
  reused_units: number;
  /** 段落级增量：本次被新内容取代的旧片段数。 */
  stale_units: number;
  total_issues: number;
  open_issues: number;
  error_message: string | null;
  created_by_name: string | null;
  source_feed_id: string | null;
  source_feed_name: string | null;
  created_at: string;
  updated_at: string;
}

export interface Asset {
  id: string;
  filename: string;
  mime_type: string | null;
  size_bytes: number;
  sha256: string;
  status: string;
  unit_count: number;
  error_message: string | null;
  created_at: string;
}

export interface KnowledgeUnit {
  id: string;
  asset_id: string;
  asset_name: string | null;
  unit_type: string;
  title: string;
  content: string;
  metadata_json: Record<string, unknown>;
  source_locator: string;
  confidence: number;
  status: string;
  created_at: string;
}

export interface QualityIssue {
  id: string;
  batch_id: string;
  asset_id: string | null;
  unit_id: string | null;
  severity: "error" | "warning" | "info";
  code: string;
  title: string;
  detail: string;
  suggestion: string | null;
  status: "open" | "resolved" | "ignored";
  resolved_by_name: string | null;
  resolved_at: string | null;
  created_at: string;
}

export interface KnowledgeRelation {
  id: string;
  source_unit_id: string;
  target_unit_id: string;
  source_title: string | null;
  target_title: string | null;
  relation_type: string;
  label: string;
  evidence_source: string;
  evidence_target: string;
  confidence: number;
  status: "suggested" | "accepted" | "rejected";
  created_at: string;
}

export interface Delivery {
  id: string;
  batch_id: string;
  batch_name: string | null;
  target_kb_id: string;
  target_kb_name: string;
  mode: "mock" | "live";
  status: string;
  message: string | null;
  external_ids: string[];
  created_by_name: string | null;
  revoked_at: string | null;
  revoked_by_name: string | null;
  revoke_message: string | null;
  created_at: string;
}

export type SourceKind = "folder" | "url";

export interface SourceFeedPayload {
  name: string;
  kind: SourceKind;
  location: string;
  scope_type: ScopeType;
  industry_code: string;
  chain_code: string;
  enterprise_id: string | null;
  purpose: PurposeType;
  attributes: BatchAttributes;
  /** 0 表示只在手动点击时同步。 */
  interval_hours: number;
  enabled: boolean;
}

export interface SourceFeed extends Omit<SourceFeedPayload, "attributes"> {
  id: string;
  kind_label: string;
  industry_name: string;
  chain_name: string;
  enterprise_name: string | null;
  template_name: string;
  attributes: BatchAttributes;
  last_sync_at: string | null;
  next_sync_at: string | null;
  last_status: string;
  last_message: string | null;
  file_count: number;
  missing_count: number;
  batch_count: number;
  created_at: string;
}

export interface SyncRun {
  id: string;
  feed_id: string;
  feed_name: string | null;
  trigger: "manual" | "schedule" | string;
  status: string;
  added: number;
  modified: number;
  removed: number;
  unchanged: number;
  skipped: number;
  batch_id: string | null;
  message: string | null;
  detail: {
    added?: { path: string; size?: number }[];
    modified?: { path: string; size?: number }[];
    removed?: { path: string }[];
    skipped?: { path: string; reason: string }[];
  };
  started_at: string;
  finished_at: string | null;
}

export interface SourcePreview {
  ok: boolean;
  message: string;
  total: number;
  files: { path: string; size: number }[];
  skipped: { path: string; reason: string }[];
}

export interface SourceSyncResult {
  feed_id: string;
  job_id: string;
  status: string;
  message: string;
}

export interface BatchDetail extends BatchSummary {
  assets: Asset[];
  units: KnowledgeUnit[];
  issues: QualityIssue[];
  relations: KnowledgeRelation[];
  deliveries: Delivery[];
  job: Job | null;
}

export type JobStatus = "queued" | "running" | "succeeded" | "failed" | "canceled";

/** 后台处理任务。界面靠它回答「还在跑吗 / 重试第几次了 / 为什么失败」。 */
export interface Job {
  id: string;
  kind: string;
  status: JobStatus;
  stage: string | null;
  progress: number;
  attempts: number;
  max_attempts: number;
  last_error: string | null;
  batch_id: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface ProcessResult {
  batch_id: string;
  status: string;
  message: string;
  job_id: string | null;
  job_status: JobStatus | null;
  inline: boolean;
}

export interface UploadResult {
  accepted: Asset[];
  duplicates: string[];
}

export interface WeKnoraStatus {
  configured: boolean;
  mock_mode: boolean;
  base_url: string;
  default_kb_id: string;
  mode_label: string;
}

export type ComputeLocation = "local" | "cloud" | "off" | "unset";

export interface ExtractorCapability {
  engine: "llm" | "rules";
  label: string;
  model: string;
  enabled: boolean;
  hint: string;
  /** 这次调用落在哪：本机/内网模型还是公网服务。 */
  location?: ComputeLocation;
}

export interface OcrCapability {
  available: boolean;
  engine: string;
  label: string;
  hint: string;
  lang: string;
  /** 能否一次解析整份长文档并跨页合并段落（云端 Unlimited-OCR 为 true）。 */
  long_document?: boolean;
  location?: ComputeLocation;
}

export interface AsrCapability {
  available: boolean;
  engine: string;
  label: string;
  hint: string;
  model: string;
  language: string;
}

export interface VideoCapability {
  available: boolean;
  engine: string;
  label: string;
  hint: string;
  keyframes: boolean;
}

export interface VisionCapability {
  available: boolean;
  label: string;
  hint: string;
  location?: ComputeLocation;
  model?: string;
}

export interface ComputeItem {
  key: string;
  label: string;
  location: ComputeLocation;
  detail: string;
}

/** 加工平面：谁在本机跑、谁在公网跑，以及什么东西会出内网。 */
export interface ComputeSummary {
  local_only: boolean;
  label: string;
  hint: string;
  items: ComputeItem[];
  outbound: string;
  stays_local: string;
}

export interface Capabilities {
  extractor: ExtractorCapability;
  ocr: OcrCapability;
  asr: AsrCapability;
  video: VideoCapability;
  vision: VisionCapability;
  compute: ComputeSummary;
}

export interface UnitList {
  items: KnowledgeUnit[];
  total: number;
}

export interface BatchCreatePayload {
  name?: string;
  scope_type: ScopeType;
  industry_code: string;
  chain_code: string;
  enterprise_id: string | null;
  purpose: PurposeType;
  attributes: BatchAttributes;
}

export type Role = "owner" | "editor" | "reviewer" | "viewer";

export type Permission = "batch:write" | "review" | "deliver" | "member:manage";

export interface Account {
  id: string;
  email: string;
  name: string;
  /** 当前所处 Agent 产品线上的角色，不是账号的固有属性。 */
  role: Role;
  role_label: string;
  is_demo: boolean;
  /** 平台运营方：可开通 Agent 产品线、跨线盘点。 */
  is_platform_admin: boolean;
}

export interface Workspace {
  id: string;
  name: string;
  slug: string;
  description?: string;
}

/** 切换器里的一项：我在这条 Agent 产品线上是什么身份。 */
export interface WorkspaceSummary {
  id: string;
  name: string;
  slug: string;
  description: string;
  role: Role;
  role_label: string;
  is_member: boolean;
  is_current: boolean;
}

/** 产品线盘点用：一条 Agent 产品线的规模。 */
export interface WorkspaceDetail {
  id: string;
  name: string;
  slug: string;
  description: string;
  is_active: boolean;
  member_count: number;
  batch_count: number;
  unit_count: number;
  open_issues: number;
  owners: string[];
  last_delivery_at: string | null;
  created_at: string;
  role: Role;
  role_label: string;
}

export interface WorkspaceCreated {
  workspace: WorkspaceDetail;
  owner_invite_path: string | null;
  owner_email: string | null;
  message: string;
}

export interface AuthState {
  user: Account;
  workspace: Workspace;
  /** 我能进的 Agent 产品线，供切换器渲染。 */
  workspaces: WorkspaceSummary[];
  permissions: Permission[];
  demo_login_enabled: boolean;
}

export interface Member {
  id: string;
  email: string;
  name: string;
  role: Role;
  role_label: string;
  is_active: boolean;
  is_demo: boolean;
  is_self: boolean;
  is_platform_admin: boolean;
  /** 本条产品线之外还属于几条线：移除前要知道会不会断掉别的线。 */
  other_workspaces: number;
  last_login_at: string | null;
  created_at: string;
}

export interface Invitation {
  id: string;
  email: string;
  role: Role;
  role_label: string;
  status: "pending" | "accepted" | "revoked" | "expired";
  invite_path: string | null;
  invited_by_name: string | null;
  /** 对方已有账号：链接只用来加入产品线，不需要重新设密码。 */
  existing_account: boolean;
  expires_at: string;
  created_at: string;
}

export interface InvitationPreview {
  workspace_name: string;
  email: string;
  role: Role;
  role_label: string;
  invited_by_name: string | null;
  existing_account: boolean;
}

export interface RoleOption {
  value: Role;
  label: string;
  description: string;
  permissions: Permission[];
}

export interface RegisterPayload {
  email: string;
  password: string;
  workspace_name: string;
  name?: string;
}
