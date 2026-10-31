"""工作区角色与权限。

角色表达的是知识生产的治理边界，不是功能开关：
编辑负责把资料做成知识，审核负责放行，管理员额外承担成员与设置。
写操作一律在后端按权限校验；前端只做展示收敛，不能当成防线。
"""

from __future__ import annotations

ROLE_OWNER = "owner"
ROLE_EDITOR = "editor"
ROLE_REVIEWER = "reviewer"
ROLE_VIEWER = "viewer"

ROLE_ORDER = (ROLE_OWNER, ROLE_EDITOR, ROLE_REVIEWER, ROLE_VIEWER)

ROLE_LABELS: dict[str, str] = {
    ROLE_OWNER: "管理员",
    ROLE_EDITOR: "编辑",
    ROLE_REVIEWER: "审核",
    ROLE_VIEWER: "只读",
}

ROLE_DESCRIPTIONS: dict[str, str] = {
    ROLE_OWNER: "全部操作，并管理成员与工作区设置",
    ROLE_EDITOR: "创建批次、上传资料、发起处理、处理质量问题",
    ROLE_REVIEWER: "确认质量问题、采纳知识关系、导入知识库",
    ROLE_VIEWER: "只读查看，不能改动任何数据",
}

# 权限点按“动作”而非“页面”定义，接口和按钮引用的都是同一份。
PERM_BATCH_WRITE = "batch:write"
PERM_REVIEW = "review"
PERM_DELIVER = "deliver"
PERM_MEMBER_MANAGE = "member:manage"

PERMISSION_LABELS: dict[str, str] = {
    PERM_BATCH_WRITE: "创建批次、上传资料或发起处理",
    PERM_REVIEW: "确认质量问题或处理知识关系",
    PERM_DELIVER: "导入知识库",
    PERM_MEMBER_MANAGE: "管理成员",
}

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    ROLE_OWNER: frozenset({PERM_BATCH_WRITE, PERM_REVIEW, PERM_DELIVER, PERM_MEMBER_MANAGE}),
    ROLE_EDITOR: frozenset({PERM_BATCH_WRITE, PERM_REVIEW}),
    ROLE_REVIEWER: frozenset({PERM_REVIEW, PERM_DELIVER}),
    ROLE_VIEWER: frozenset(),
}

# 只允许邀请非管理员角色；管理员既有人数的守护逻辑，也避免“一键提权”。
INVITABLE_ROLES = (ROLE_EDITOR, ROLE_REVIEWER, ROLE_VIEWER)


def permissions_for(role: str) -> list[str]:
    return sorted(ROLE_PERMISSIONS.get(role, frozenset()))


def has_permission(role: str, permission: str) -> bool:
    return permission in ROLE_PERMISSIONS.get(role, frozenset())


def role_label(role: str) -> str:
    return ROLE_LABELS.get(role, role)
