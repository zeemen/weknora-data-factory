import type {
  AuthState,
  BatchCreatePayload,
  BatchDetail,
  BatchSummary,
  Capabilities,
  CatalogOptions,
  Delivery,
  Invitation,
  InvitationPreview,
  Job,
  KnowledgeRelation,
  Member,
  ProcessResult,
  QualityIssue,
  RegisterPayload,
  Role,
  RoleOption,
  SourceFeed,
  SourceFeedPayload,
  SourcePreview,
  SourceSyncResult,
  SyncRun,
  UnitList,
  UploadResult,
  WeKnoraStatus,
  WorkspaceCreated,
  WorkspaceDetail,
} from "./types";

const API_BASE = import.meta.env.VITE_API_BASE_URL || "/api/v1";

/** 会话失效时广播，让 AuthProvider 统一把用户带回登录页。 */
export const AUTH_EXPIRED_EVENT = "kh:auth-expired";

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, { credentials: "include", ...init });
  } catch {
    throw new ApiError("无法连接服务，请确认 API 已启动。", 0);
  }
  if (!response.ok) {
    let message = `请求失败（${response.status}）`;
    try {
      const data = await response.json();
      if (typeof data.detail === "string") {
        message = data.detail;
      }
    } catch {
      // Keep the status-based fallback.
    }
    if (response.status === 401) {
      window.dispatchEvent(new CustomEvent(AUTH_EXPIRED_EVENT));
    }
    throw new ApiError(message, response.status);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return response.json() as Promise<T>;
}

function jsonInit(method: string, body: unknown): RequestInit {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

export const api = {
  me: () => request<AuthState>("/auth/me"),

  login: (email: string, password: string) =>
    request<AuthState>("/auth/login", jsonInit("POST", { email, password })),

  register: (payload: RegisterPayload) =>
    request<AuthState>("/auth/register", jsonInit("POST", payload)),

  demoLogin: () => request<AuthState>("/auth/demo", { method: "POST" }),

  logout: () => request<void>("/auth/logout", { method: "POST" }),

  getOptions: () => request<CatalogOptions>("/meta/options"),

  getCapabilities: () => request<Capabilities>("/meta/capabilities"),

  listBatches: (limit = 50, status?: string) => {
    const params = new URLSearchParams({ limit: String(limit) });
    if (status) params.set("status", status);
    return request<BatchSummary[]>(`/batches?${params.toString()}`);
  },

  createBatch: (payload: BatchCreatePayload) =>
    request<BatchSummary>("/batches", jsonInit("POST", payload)),

  getBatch: (batchId: string) => request<BatchDetail>(`/batches/${batchId}`),

  uploadAssets: (batchId: string, files: File[]) => {
    const form = new FormData();
    files.forEach((file) => form.append("files", file, file.name));
    return request<UploadResult>(`/batches/${batchId}/assets`, {
      method: "POST",
      body: form,
    });
  },

  processBatch: (batchId: string) =>
    request<ProcessResult>(`/batches/${batchId}/process`, { method: "POST" }),

  listJobs: (status = "", limit = 30) => {
    const params = new URLSearchParams({ limit: String(limit) });
    if (status) params.set("status", status);
    return request<Job[]>(`/jobs?${params.toString()}`);
  },

  updateIssue: (issueId: string, status: QualityIssue["status"]) =>
    request<QualityIssue>(`/issues/${issueId}`, jsonInit("PATCH", { status })),

  updateRelation: (relationId: string, status: KnowledgeRelation["status"]) =>
    request<KnowledgeRelation>(`/relations/${relationId}`, jsonInit("PATCH", { status })),

  deliverBatch: (batchId: string, kbId: string, kbName: string) =>
    request<Delivery>(
      `/batches/${batchId}/deliveries`,
      jsonInit("POST", { kb_id: kbId, kb_name: kbName }),
    ),

  listDeliveries: () => request<Delivery[]>("/deliveries"),

  revokeDelivery: (deliveryId: string, reason?: string) =>
    request<Delivery>(
      `/deliveries/${deliveryId}/revoke`,
      jsonInit("POST", { reason: reason || null }),
    ),

  listSources: () => request<SourceFeed[]>("/sources"),

  createSource: (payload: SourceFeedPayload) =>
    request<SourceFeed>("/sources", jsonInit("POST", payload)),

  updateSource: (
    feedId: string,
    payload: Partial<Pick<SourceFeedPayload, "name" | "location" | "interval_hours" | "enabled">>,
  ) => request<SourceFeed>(`/sources/${feedId}`, jsonInit("PATCH", payload)),

  deleteSource: (feedId: string) =>
    request<void>(`/sources/${feedId}`, { method: "DELETE" }),

  previewSource: (payload: SourceFeedPayload) =>
    request<SourcePreview>("/sources/preview", jsonInit("POST", payload)),

  syncSource: (feedId: string) =>
    request<SourceSyncResult>(`/sources/${feedId}/sync`, { method: "POST" }),

  listSourceRuns: (feedId: string, limit = 20) =>
    request<SyncRun[]>(`/sources/${feedId}/runs?limit=${limit}`),

  listSyncRuns: (limit = 30) => request<SyncRun[]>(`/sync-runs?limit=${limit}`),

  listUnits: (query = "", scope = "", industry = "", limit = 100) => {
    const params = new URLSearchParams({ limit: String(limit) });
    if (query) params.set("q", query);
    if (scope) params.set("scope_type", scope);
    if (industry) params.set("industry_code", industry);
    return request<UnitList>(`/units?${params.toString()}`);
  },

  getWeKnoraStatus: () => request<WeKnoraStatus>("/integrations/weknora/status"),

  listMembers: () => request<Member[]>("/members"),

  listWorkspaces: () => request<WorkspaceDetail[]>("/workspaces"),

  openWorkspace: (payload: {
    name: string;
    description?: string;
    owner_email?: string | null;
  }) => request<WorkspaceCreated>("/workspaces", jsonInit("POST", payload)),

  updateWorkspace: (workspaceId: string, payload: { name?: string; description?: string }) =>
    request<WorkspaceDetail>(`/workspaces/${workspaceId}`, jsonInit("PATCH", payload)),

  platformOverview: () => request<WorkspaceDetail[]>("/platform/overview"),

  switchWorkspace: (workspaceId: string) =>
    request<AuthState>("/auth/workspace", jsonInit("POST", { workspace_id: workspaceId })),

  listRoles: () => request<RoleOption[]>("/members/roles"),

  updateMemberRole: (memberId: string, role: Role) =>
    request<Member>(`/members/${memberId}`, jsonInit("PATCH", { role })),

  removeMember: (memberId: string) =>
    request<Member>(`/members/${memberId}`, { method: "DELETE" }),

  listInvitations: () => request<Invitation[]>("/members/invitations"),

  createInvitation: (email: string, role: Role) =>
    request<Invitation>("/members/invitations", jsonInit("POST", { email, role })),

  revokeInvitation: (invitationId: string) =>
    request<Invitation>(`/members/invitations/${invitationId}`, { method: "DELETE" }),

  previewInvitation: (token: string) =>
    request<InvitationPreview>(`/invitations/${token}`),

  acceptInvitation: (token: string, payload: { name?: string; password: string }) =>
    request<AuthState>(`/invitations/${token}/accept`, jsonInit("POST", payload)),
};
