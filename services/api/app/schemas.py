from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

ScopeType = Literal["industry", "chain", "enterprise"]
PurposeType = Literal["education_tutoring", "tourism_guide", "general"]


class BatchCreate(BaseModel):
    name: str | None = Field(default=None, max_length=160)
    scope_type: ScopeType
    industry_code: str = Field(min_length=1, max_length=48)
    chain_code: str = Field(min_length=1, max_length=48)
    enterprise_id: str | None = Field(default=None, max_length=64)
    purpose: PurposeType
    attributes: dict[str, Any] = Field(default_factory=dict)

    @field_validator("attributes")
    @classmethod
    def validate_attributes(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > 30:
            raise ValueError("自定义属性不能超过 30 项")
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 64:
                raise ValueError("属性键必须是 64 字符以内的字符串")
            if item is not None and not isinstance(item, (str, int, float, bool)):
                raise ValueError("属性值只能是字符串、数字或布尔值")
            if isinstance(item, str) and len(item) > 1000:
                raise ValueError("单个属性值不能超过 1000 字符")
        return value


class BatchAttributesUpdate(BaseModel):
    attributes: dict[str, Any]

    @field_validator("attributes")
    @classmethod
    def validate_attributes(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > 30:
            raise ValueError("自定义属性不能超过 30 项")
        return value


class BatchSummary(BaseModel):
    id: str
    name: str
    scope_type: str
    industry_code: str
    industry_name: str
    chain_code: str
    chain_name: str
    enterprise_id: str | None
    enterprise_name: str | None
    purpose: str
    template_name: str
    attributes: dict[str, Any]
    status: str
    engine: str = "rules"
    engine_model: str | None = None
    engine_note: str | None = None
    total_assets: int
    total_units: int
    # 段落级增量：本次沿用了多少未变化片段、取代了多少旧片段。
    reused_units: int = 0
    stale_units: int = 0
    total_issues: int
    open_issues: int
    error_message: str | None
    created_by_name: str | None = None
    source_feed_id: str | None = None
    source_feed_name: str | None = None
    created_at: datetime
    updated_at: datetime


class AssetResponse(BaseModel):
    id: str
    filename: str
    mime_type: str | None
    size_bytes: int
    sha256: str
    status: str
    unit_count: int
    error_message: str | None
    created_at: datetime


class UnitResponse(BaseModel):
    id: str
    asset_id: str
    asset_name: str | None = None
    unit_type: str
    title: str
    content: str
    metadata_json: dict[str, Any]
    source_locator: str
    confidence: int
    status: str
    created_at: datetime


class IssueResponse(BaseModel):
    id: str
    batch_id: str
    asset_id: str | None
    unit_id: str | None
    severity: str
    code: str
    title: str
    detail: str
    suggestion: str | None
    status: str
    resolved_by_name: str | None = None
    resolved_at: datetime | None = None
    created_at: datetime


class RelationResponse(BaseModel):
    id: str
    source_unit_id: str
    target_unit_id: str
    source_title: str | None = None
    target_title: str | None = None
    relation_type: str
    label: str
    evidence_source: str
    evidence_target: str
    confidence: int
    status: str
    created_at: datetime


class DeliveryResponse(BaseModel):
    id: str
    batch_id: str
    batch_name: str | None = None
    target_kb_id: str
    target_kb_name: str
    mode: str
    status: str
    message: str | None
    external_ids: list[str]
    delivered_entries: int = 0
    created_by_name: str | None = None
    revoked_at: datetime | None = None
    revoked_by_name: str | None = None
    revoke_message: str | None = None
    created_at: datetime


class JobResponse(BaseModel):
    """后台任务。界面靠它显示"还在处理 / 正在重试第 2 次 / 已经失败"。"""

    id: str
    kind: str
    status: str
    stage: str | None = None
    progress: int = 0
    attempts: int = 0
    max_attempts: int = 3
    last_error: str | None = None
    batch_id: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class BatchDetail(BatchSummary):
    assets: list[AssetResponse]
    units: list[UnitResponse]
    issues: list[IssueResponse]
    relations: list[RelationResponse]
    deliveries: list[DeliveryResponse]
    job: JobResponse | None = None


class IssueUpdate(BaseModel):
    status: Literal["resolved", "ignored", "open"]


class RelationUpdate(BaseModel):
    status: Literal["accepted", "rejected", "suggested"]


class DeliveryCreate(BaseModel):
    kb_id: str | None = Field(default=None, max_length=128)
    kb_name: str | None = Field(default=None, max_length=160)


class DeliveryRevoke(BaseModel):
    """撤销说明。写清"为什么撤回"比只留一个时间戳有用得多。"""

    reason: str | None = Field(default=None, max_length=500)


class SourceFeedCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    # folder：服务端可访问的目录；url：远程清单，每行一个文件地址。
    kind: Literal["folder", "url"] = "folder"
    location: str = Field(min_length=1, max_length=2000)
    scope_type: ScopeType
    industry_code: str = Field(min_length=1, max_length=48)
    chain_code: str = Field(min_length=1, max_length=48)
    enterprise_id: str | None = Field(default=None, max_length=64)
    purpose: PurposeType
    attributes: dict[str, Any] = Field(default_factory=dict)
    # 0 表示只在手动点击时同步；上限 30 天，再长就没有"周期"的意义了。
    interval_hours: int = Field(default=24, ge=0, le=720)
    enabled: bool = True

    @field_validator("attributes")
    @classmethod
    def validate_attributes(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > 30:
            raise ValueError("自定义属性不能超过 30 项")
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 64:
                raise ValueError("属性键必须是 64 字符以内的字符串")
            if item is not None and not isinstance(item, (str, int, float, bool)):
                raise ValueError("属性值只能是字符串、数字或布尔值")
            if isinstance(item, str) and len(item) > 1000:
                raise ValueError("单个属性值不能超过 1000 字符")
        return value


class SourceFeedUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    location: str | None = Field(default=None, min_length=1, max_length=2000)
    attributes: dict[str, Any] | None = None
    interval_hours: int | None = Field(default=None, ge=0, le=720)
    enabled: bool | None = None


class SourceFeedResponse(BaseModel):
    id: str
    name: str
    kind: str
    kind_label: str
    location: str
    scope_type: str
    industry_code: str
    industry_name: str
    chain_code: str
    chain_name: str
    enterprise_id: str | None
    enterprise_name: str | None
    purpose: str
    template_name: str
    attributes: dict[str, Any]
    interval_hours: int
    enabled: bool
    last_sync_at: datetime | None
    next_sync_at: datetime | None
    last_status: str
    last_message: str | None
    file_count: int = 0
    missing_count: int = 0
    batch_count: int = 0
    created_at: datetime


class SyncRunResponse(BaseModel):
    id: str
    feed_id: str
    feed_name: str | None = None
    trigger: str
    status: str
    added: int
    modified: int
    removed: int
    unchanged: int
    skipped: int
    batch_id: str | None
    message: str | None
    detail: dict[str, Any] = Field(default_factory=dict)
    started_at: datetime
    finished_at: datetime | None


class SourcePreview(BaseModel):
    """建数据源之前的试扫结果：路径对不对、能读到多少份、哪些会被跳过。"""

    ok: bool
    message: str
    total: int = 0
    files: list[dict[str, Any]] = Field(default_factory=list)
    skipped: list[dict[str, Any]] = Field(default_factory=list)


class SourceSyncResponse(BaseModel):
    feed_id: str
    job_id: str
    status: str
    message: str


class UploadResult(BaseModel):
    accepted: list[AssetResponse]
    duplicates: list[str]


class ProcessResponse(BaseModel):
    batch_id: str
    status: str
    message: str
    job_id: str | None = None
    job_status: str | None = None
    # 同步模式（JOB_INLINE）下处理已经结束，前端不该再轮询。
    inline: bool = False


class WeKnoraStatus(BaseModel):
    configured: bool
    mock_mode: bool
    base_url: str
    default_kb_id: str
    mode_label: str


class HealthResponse(BaseModel):
    status: str
    app: str
    environment: str


class ExtractorCapability(BaseModel):
    engine: str
    label: str
    model: str
    enabled: bool
    hint: str
    # 这次调用落在哪：local（本机/内网模型）或 cloud（公网服务）。
    location: str = "local"


class OcrCapability(BaseModel):
    available: bool
    engine: str
    label: str
    hint: str
    lang: str
    # 能否一次解析整份长文档并跨页合并段落。云端 Unlimited-OCR 为 True，
    # 本地逐页识别的 PaddleOCR 为 False —— 界面据此说明「长文档」能力差异。
    long_document: bool = False
    location: str = "local"


class AsrCapability(BaseModel):
    available: bool
    engine: str
    label: str
    hint: str
    model: str
    language: str


class VideoCapability(BaseModel):
    available: bool
    engine: str
    label: str
    hint: str
    keyframes: bool


class VisionCapability(BaseModel):
    available: bool
    label: str
    hint: str
    location: str = "unset"
    model: str = ""


class ComputeItem(BaseModel):
    key: str
    label: str
    # local / cloud / off：off 表示这个能力这次不参与加工。
    location: str
    detail: str


class ComputeSummary(BaseModel):
    """加工平面：谁在本机跑、谁在公网跑，以及什么东西会出内网。"""

    local_only: bool
    label: str
    hint: str
    items: list[ComputeItem]
    outbound: str
    stays_local: str


class CapabilitiesResponse(BaseModel):
    extractor: ExtractorCapability
    ocr: OcrCapability
    asr: AsrCapability
    video: VideoCapability
    vision: VisionCapability
    compute: ComputeSummary


class UnitListResponse(BaseModel):
    items: list[UnitResponse]
    total: int


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=190)
    password: str = Field(min_length=8, max_length=128)
    workspace_name: str = Field(min_length=1, max_length=120)
    name: str | None = Field(default=None, max_length=80)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=190)
    password: str = Field(min_length=1, max_length=128)


class UserResponse(BaseModel):
    id: str
    email: str
    name: str
    role: str
    role_label: str
    is_demo: bool
    # 平台运营方：可开通 Agent 产品线、跨线盘点，不参与具体资料加工。
    is_platform_admin: bool = False


class WorkspaceResponse(BaseModel):
    id: str
    name: str
    slug: str
    description: str = ""


class WorkspaceSummary(BaseModel):
    """切换器里的一项：我在这条产品线上是什么身份。"""

    id: str
    name: str
    slug: str
    description: str = ""
    role: str
    role_label: str
    is_member: bool = True
    is_current: bool = False


class AuthResponse(BaseModel):
    user: UserResponse
    workspace: WorkspaceResponse
    workspaces: list[WorkspaceSummary] = Field(default_factory=list)
    permissions: list[str]
    demo_login_enabled: bool


class WorkspaceSwitchRequest(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)


class WorkspaceCreate(BaseModel):
    """开通一条 Agent 产品线：一个 Agent 产品对应一个知识库工作区。"""

    name: str = Field(min_length=2, max_length=120)
    description: str = Field(default="", max_length=1000)
    # 首位负责人：邮箱未注册时自动生成邀请链接，由平台转交。
    owner_email: str | None = Field(default=None, max_length=190)
    owner_name: str | None = Field(default=None, max_length=80)


class WorkspaceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=1000)


class WorkspaceDetail(BaseModel):
    id: str
    name: str
    slug: str
    description: str
    is_active: bool
    member_count: int
    batch_count: int
    unit_count: int
    open_issues: int
    owners: list[str] = Field(default_factory=list)
    last_delivery_at: datetime | None = None
    created_at: datetime
    # 我在本条产品线上的角色（平台管理员看别家产品线时按管理员展示）。
    role: str = "viewer"
    role_label: str = "只读"


class WorkspaceCreated(BaseModel):
    workspace: WorkspaceDetail
    owner_invite_path: str | None = None
    owner_email: str | None = None
    message: str


class MemberResponse(BaseModel):
    id: str
    email: str
    name: str
    role: str
    role_label: str
    is_active: bool
    is_demo: bool
    is_self: bool
    is_platform_admin: bool = False
    # 这条产品线之外还属于几条线：移除他之前要能看出来会不会顺手断掉别的线。
    other_workspaces: int = 0
    last_login_at: datetime | None
    created_at: datetime


class MemberRoleUpdate(BaseModel):
    role: Literal["owner", "editor", "reviewer", "viewer"]


class InvitationCreate(BaseModel):
    email: str = Field(min_length=3, max_length=190)
    role: Literal["editor", "reviewer", "viewer"] = "editor"


class InvitationResponse(BaseModel):
    id: str
    email: str
    role: str
    role_label: str
    status: str
    invite_path: str | None = None
    invited_by_name: str | None = None
    # 对方已有账号：链接只用来加入产品线，不让其再设一次密码。
    existing_account: bool = False
    expires_at: datetime
    created_at: datetime


class InvitationPreview(BaseModel):
    workspace_name: str
    email: str
    role: str
    role_label: str
    invited_by_name: str | None = None
    # 已有账号的人不该被要求再注册一遍：前端据此换成「登录后加入」。
    existing_account: bool = False


class AcceptInvitationRequest(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    password: str = Field(default="", max_length=128)


class RoleOption(BaseModel):
    value: str
    label: str
    description: str
    permissions: list[str]
