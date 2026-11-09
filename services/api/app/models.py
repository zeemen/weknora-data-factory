from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def new_id() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(UTC)


class Workspace(Base):
    """租户边界，同时就是一个 Agent 产品线的知识库。

    旅伴 Agent 和教育 Agent 各占一个工作区：两条业务线的资料、知识单元、
    交付记录彼此不可见，成员也各自独立。工作区之间不做继承，避免"顺手看到
    别人家资料"这种最难查的串线。
    """

    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    # 面向人的一句话说明：这条产品线供哪个 Agent 用、资料范围是什么。
    # 数据团队交接时，光看名字「教育」分不清是题库还是教案。
    description: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # 不开外键：workspaces 与 users 互相引用会形成建表环，
    # 这里的「谁开通的」只是留痕，不需要级联约束。
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class User(Base):
    """一个人只有一个账号，可以同时属于多条 Agent 产品线。

    同一批审核专家往往同时支持旅伴和教育两条线，如果账号绑死在一个工作区，
    就得给同一个人开两个邮箱两套密码 —— 既难管，审计也会分裂成两个"他"。

    ``workspace_id`` / ``role`` 保留为主归属的镜像字段：仅供旧查询与展示使用，
    权限判定一律读 ``Membership``，不要在这两个字段上加新逻辑。
    """

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    email: Mapped[str] = mapped_column(String(190), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(80))
    role: Mapped[str] = mapped_column(String(24), default="owner")
    password_salt: Mapped[str] = mapped_column(String(64))
    password_hash: Mapped[str] = mapped_column(String(128))
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    # 平台运营方：负责开通与关停 Agent 产品线、查看全局规模，
    # 不参与具体资料的加工审核（虽然进入某条线时按管理员处理，便于排障）。
    is_platform_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    # 移除成员用停用而非删除：知识单元上的归属和审计痕迹要留下。
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Membership(Base):
    """某人在某条 Agent 产品线里的身份。

    「谁加工、谁放行」是线内治理，所以角色挂在这里而不是账号上：
    同一个人可以是教育线的审核、旅伴线的只读，两条线的判断互不影响。
    """

    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("workspace_id", "user_id", name="uq_membership"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    role: Mapped[str] = mapped_column(String(24), default="viewer")
    # 退出某条线时只置 false：历史批次上的 created_by 仍然要指得回人。
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Invitation(Base):
    """成员邀请。

    没有邮件通道也能用：生成一次性链接，由管理员自行转发。
    令牌同样只存摘要，链接外泄不足以伪造记录。
    """

    __tablename__ = "invitations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    email: Mapped[str] = mapped_column(String(190), index=True)
    role: Mapped[str] = mapped_column(String(24))
    # 被邀请人已有账号时直指该账号：接受时不再走"设密码建账号"，
    # 而是登录后加入产品线，避免同一个人被要求注册第二遍。
    user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id"), nullable=True, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    invited_by: Mapped[str | None] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuthSession(Base):
    """登录会话只保存令牌摘要，令牌本身只在客户端。

    ``workspace_id`` 是这次会话当前站在哪条 Agent 产品线上。切换产品线
    只改这一列，不重新登录 —— 切一次就得重新输密码，人很快就会开始用
    同一个浏览器标签混着看两条线。
    """

    __tablename__ = "auth_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    workspace_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Batch(Base):
    __tablename__ = "batches"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    name: Mapped[str] = mapped_column(String(160))
    scope_type: Mapped[str] = mapped_column(String(24), index=True)
    industry_code: Mapped[str] = mapped_column(String(48), index=True)
    industry_name: Mapped[str] = mapped_column(String(80))
    chain_code: Mapped[str] = mapped_column(String(48))
    chain_name: Mapped[str] = mapped_column(String(120))
    enterprise_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    enterprise_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    purpose: Mapped[str] = mapped_column(String(48), index=True)
    template_name: Mapped[str] = mapped_column(String(120))
    attributes: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), index=True, default="draft")
    # 处理引擎：rules（确定性规则）或 llm（大模型增强）。界面上要能看出这批数据是谁加工的。
    engine: Mapped[str] = mapped_column(String(24), default="rules")
    engine_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    engine_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    total_assets: Mapped[int] = mapped_column(Integer, default=0)
    total_units: Mapped[int] = mapped_column(Integer, default=0)
    # 段落级增量：本次处理复用了多少个未变化段落、取代了多少个旧段落。
    # 没有这两列之前，改一个错别字也会把整份资料的所有片段重新生成一遍。
    reused_units: Mapped[int] = mapped_column(Integer, default=0)
    stale_units: Mapped[int] = mapped_column(Integer, default=0)
    total_issues: Mapped[int] = mapped_column(Integer, default=0)
    open_issues: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    # 从数据源同步来的批次要能追溯回去，否则人看到一批陌生资料不知道它们从哪冒出来的。
    source_feed_id: Mapped[str | None] = mapped_column(
        ForeignKey("source_feeds.id"), nullable=True, index=True
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class SourceAsset(Base):
    __tablename__ = "source_assets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    batch_id: Mapped[str] = mapped_column(ForeignKey("batches.id"), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    stored_path: Mapped[str] = mapped_column(String(500))
    mime_type: Mapped[str | None] = mapped_column(String(160), nullable=True)
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(32), default="uploaded")
    unit_count: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 数据源同步来的文件在源里的相对路径（手动上传的资料为空）。
    # 段落级增量靠它把「这次的文件」和「上次的段落指纹」对上。
    relative_path: Mapped[str | None] = mapped_column(String(700), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class KnowledgeUnit(Base):
    __tablename__ = "knowledge_units"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    batch_id: Mapped[str] = mapped_column(ForeignKey("batches.id"), index=True)
    asset_id: Mapped[str] = mapped_column(ForeignKey("source_assets.id"), index=True)
    unit_type: Mapped[str] = mapped_column(String(48), default="section")
    title: Mapped[str] = mapped_column(String(255))
    content: Mapped[str] = mapped_column(Text)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    source_locator: Mapped[str] = mapped_column(String(255))
    position: Mapped[int] = mapped_column(Integer, default=0)
    confidence: Mapped[int] = mapped_column(Integer, default=80)
    # auto_checked：正常；superseded：源文件更新后该段落已被新版本取代。
    # 被取代的单元保留在原批次里（人还能看到、还能追溯），但不再参与交付。
    status: Mapped[str] = mapped_column(String(32), default="auto_checked")
    # 单元级外部映射：该单元对应的 WeKnora 知识条目 ID。交付时按文档粒度上行，
    # 一份文档（一个 asset）覆盖的单元都记同一个 knowledge_id，便于单条追溯与重导。
    weknora_knowledge_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class QualityIssue(Base):
    __tablename__ = "quality_issues"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    batch_id: Mapped[str] = mapped_column(ForeignKey("batches.id"), index=True)
    asset_id: Mapped[str | None] = mapped_column(
        ForeignKey("source_assets.id"), nullable=True, index=True
    )
    unit_id: Mapped[str | None] = mapped_column(
        ForeignKey("knowledge_units.id"), nullable=True, index=True
    )
    severity: Mapped[str] = mapped_column(String(16), default="warning")
    code: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(255))
    detail: Mapped[str] = mapped_column(Text)
    suggestion: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="open")
    resolved_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class KnowledgeRelation(Base):
    __tablename__ = "knowledge_relations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    batch_id: Mapped[str] = mapped_column(ForeignKey("batches.id"), index=True)
    source_unit_id: Mapped[str] = mapped_column(ForeignKey("knowledge_units.id"))
    target_unit_id: Mapped[str] = mapped_column(ForeignKey("knowledge_units.id"))
    relation_type: Mapped[str] = mapped_column(String(48))
    label: Mapped[str] = mapped_column(String(80))
    evidence_source: Mapped[str] = mapped_column(Text)
    evidence_target: Mapped[str] = mapped_column(Text)
    confidence: Mapped[int] = mapped_column(Integer, default=60)
    status: Mapped[str] = mapped_column(String(24), default="suggested")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Delivery(Base):
    __tablename__ = "deliveries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    batch_id: Mapped[str] = mapped_column(ForeignKey("batches.id"), index=True)
    target_kb_id: Mapped[str] = mapped_column(String(128))
    target_kb_name: Mapped[str] = mapped_column(String(160))
    mode: Mapped[str] = mapped_column(String(24), default="mock")
    status: Mapped[str] = mapped_column(String(24), default="processing")
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    # 计量骨架：本次交付实际上行到 WeKnora 的知识条目（文档）数。
    # 云端识别页数、模型调用次数等更细的成本项待接入真实云端凭据后补充。
    delivered_entries: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    # 撤销不是删除记录：目标知识库里那份内容确实被删了才写 revoked_at，
    # 失败时保持原样并写 revoke_message，界面才不会显示一个没生效的"已撤销"。
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    revoke_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SourceFeed(Base):
    """周期数据源：一个目录或一份远程清单，按固定周期检查变化。

    为什么要存归属模板：从共享盘同步来的资料，如果不带上"哪个行业、哪个环节、
    什么用途"，处理时匹配不到模板、交付时也分不了类 —— 同步来的东西等于白同步。
    """

    __tablename__ = "source_feeds"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    name: Mapped[str] = mapped_column(String(160))
    # folder：服务端可访问的目录（共享盘、NAS 同步目录）；url：远程清单，每行一个文件地址。
    kind: Mapped[str] = mapped_column(String(16), default="folder")
    location: Mapped[str] = mapped_column(Text)

    scope_type: Mapped[str] = mapped_column(String(24))
    industry_code: Mapped[str] = mapped_column(String(48))
    industry_name: Mapped[str] = mapped_column(String(80))
    chain_code: Mapped[str] = mapped_column(String(48))
    chain_name: Mapped[str] = mapped_column(String(120))
    enterprise_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    enterprise_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    purpose: Mapped[str] = mapped_column(String(48))
    template_name: Mapped[str] = mapped_column(String(120))
    attributes: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    # 0 表示只在手动点击时同步。
    interval_hours: Mapped[int] = mapped_column(Integer, default=24)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_sync_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 到期时间存在库里而不是内存定时器里：进程重启后照样能补跑错过的周期。
    next_sync_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    last_status: Mapped[str] = mapped_column(String(24), default="idle")
    last_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class SourceFile(Base):
    """上次同步时见到过的文件。

    只存指纹不存内容：判断"变没变"只需要 sha256，把原件再存一份纯属浪费磁盘 ——
    原件已经在批次目录里留着了。
    """

    __tablename__ = "source_files"
    __table_args__ = (UniqueConstraint("feed_id", "relative_path", name="uq_source_file"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    feed_id: Mapped[str] = mapped_column(ForeignKey("source_feeds.id"), index=True)
    relative_path: Mapped[str] = mapped_column(String(700))
    filename: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    # active：这次还见得到；missing：源里已消失，但知识单元没删，等人决定是否下架。
    state: Mapped[str] = mapped_column(String(16), default="active")
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class SourceParagraph(Base):
    """数据源文件里一个段落（知识片段）的内容指纹。

    为什么按段落再记一份指纹：SourceFile 的 sha256 只能回答「文件变没变」，
    回答不了「哪一段变了」。共享盘里的教材改一个错别字，整份重新走一遍
    大模型抽取既费钱，也会把已经确认过的片段全部换成新的、无人复核的版本。

    每行指向当前版本段落对应的那个知识单元；内容相同的段落跨版本命中同一行
    （改回去也算命中），所以唯一键是 (feed_id, relative_path, fingerprint)。
    """

    __tablename__ = "source_paragraphs"
    __table_args__ = (
        UniqueConstraint("feed_id", "relative_path", "fingerprint", name="uq_source_paragraph"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    feed_id: Mapped[str] = mapped_column(ForeignKey("source_feeds.id"), index=True)
    relative_path: Mapped[str] = mapped_column(String(700))
    # 归一化正文的 sha256：空行、行尾空白、全半角空格的差异不算内容变化。
    fingerprint: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(255))
    locator: Mapped[str] = mapped_column(String(255))
    char_count: Mapped[int] = mapped_column(Integer, default=0)
    # 指向该段落当前版本的知识单元（可能在历史批次里）。
    unit_id: Mapped[str | None] = mapped_column(
        ForeignKey("knowledge_units.id"), nullable=True
    )
    batch_id: Mapped[str | None] = mapped_column(
        ForeignKey("batches.id"), nullable=True, index=True
    )
    # active：仍是当前版本；superseded：已被新内容取代（保留行，改回去时还能命中）。
    state: Mapped[str] = mapped_column(String(16), default="active")
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SyncRun(Base):
    """一次同步的结果。变化明细只留摘要，完整的按上限截断。"""

    __tablename__ = "sync_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    feed_id: Mapped[str] = mapped_column(ForeignKey("source_feeds.id"), index=True)
    trigger: Mapped[str] = mapped_column(String(16), default="manual")
    status: Mapped[str] = mapped_column(String(24), default="running")
    added: Mapped[int] = mapped_column(Integer, default=0)
    modified: Mapped[int] = mapped_column(Integer, default=0)
    removed: Mapped[int] = mapped_column(Integer, default=0)
    unchanged: Mapped[int] = mapped_column(Integer, default=0)
    skipped: Mapped[int] = mapped_column(Integer, default=0)
    # 有变化才会建增量批次，没变化时是空的。
    batch_id: Mapped[str | None] = mapped_column(
        ForeignKey("batches.id"), nullable=True, index=True
    )
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    detail_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Job(Base):
    """后台任务队列，用数据库当队列。

    不引入 Redis 是有意的：这个产品的部署目标是单机或小集群，多背一个中间件
    会让"装起来就能用"变成"还得先运维 Redis"。抢任务靠
    `UPDATE ... WHERE status='queued'` 的原子性，即使多进程同时抢也只有一方成功。

    `locked_at` 是给崩溃恢复用的：worker 挂在 running 状态时，超过租期的任务
    会被重新放回队列，否则一次 OOM 就会让批次永远停在"处理中"。
    """

    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_claim", "status", "run_after", "priority"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    batch_id: Mapped[str | None] = mapped_column(
        ForeignKey("batches.id"), nullable=True, index=True
    )
    # 去重键：处理任务按批次去重，同步任务按数据源去重。只有它能把
    # "同一个数据源的定时任务"和"用户手点的立即同步"收敛成一个。
    dedupe_key: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(48))
    status: Mapped[str] = mapped_column(String(24), default="queued", index=True)
    priority: Mapped[int] = mapped_column(Integer, default=0)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    # 进度只用于界面上让人知道"还在动"，不参与任何判定。
    progress: Mapped[int] = mapped_column(Integer, default=0)
    stage: Mapped[str | None] = mapped_column(String(48), nullable=True)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    worker_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    locked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
