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
    total_issues: int
    open_issues: int
    error_message: str | None
    created_by_name: str | None = None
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
    created_by_name: str | None = None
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


class OcrCapability(BaseModel):
    available: bool
    engine: str
    label: str
    hint: str
    lang: str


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


class CapabilitiesResponse(BaseModel):
    extractor: ExtractorCapability
    ocr: OcrCapability
    asr: AsrCapability
    video: VideoCapability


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


class WorkspaceResponse(BaseModel):
    id: str
    name: str
    slug: str


class AuthResponse(BaseModel):
    user: UserResponse
    workspace: WorkspaceResponse
    permissions: list[str]
    demo_login_enabled: bool


class MemberResponse(BaseModel):
    id: str
    email: str
    name: str
    role: str
    role_label: str
    is_active: bool
    is_demo: bool
    is_self: bool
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
    expires_at: datetime
    created_at: datetime


class InvitationPreview(BaseModel):
    workspace_name: str
    email: str
    role: str
    role_label: str
    invited_by_name: str | None = None


class AcceptInvitationRequest(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    password: str = Field(min_length=8, max_length=128)


class RoleOption(BaseModel):
    value: str
    label: str
    description: str
    permissions: list[str]
