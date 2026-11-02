import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Check,
  Copy,
  EnvelopeSimple,
  Plus,
  ShieldCheck,
  Stack,
  UserPlus,
  X,
} from "@phosphor-icons/react";
import { useState } from "react";
import { EmptyState, ErrorState, PageSkeleton } from "../components/Feedback";
import { PlainBadge } from "../components/StatusBadge";
import { useToast } from "../components/Toast";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { formatDate, getErrorMessage } from "../lib/format";
import type { Invitation, Member, Role, WorkspaceCreated, WorkspaceDetail } from "../lib/types";

const roleTone: Record<string, "neutral" | "progress" | "success" | "warning"> = {
  owner: "success",
  editor: "progress",
  reviewer: "warning",
  viewer: "neutral",
};

const roleSummary = [
  { label: "管理员", detail: "本条产品线全部操作，并管理成员" },
  { label: "编辑", detail: "建批次、上传、发起处理、处理问题" },
  { label: "审核", detail: "确认问题、采用关系、导入知识库" },
  { label: "只读", detail: "只能查看，不能改动数据" },
];

function InviteDialog({
  roles,
  onClose,
  onCreated,
}: {
  roles: { value: Role; label: string; description: string }[];
  onClose: () => void;
  onCreated: (invitation: Invitation) => void;
}) {
  const { showToast } = useToast();
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("editor");

  const mutation = useMutation({
    mutationFn: () => api.createInvitation(email.trim(), role),
    onSuccess: (invitation) => onCreated(invitation),
    onError: (error) => showToast(getErrorMessage(error), "error"),
  });

  return (
    <div className="fixed inset-0 z-40 grid place-items-center bg-ink/25 px-4 py-8">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="invite-title"
        className="panel w-full max-w-[440px] p-5 sm:p-6"
      >
        <div className="flex items-start justify-between gap-4">
          <div>
            <h2 id="invite-title" className="text-[16px] font-medium">
              邀请成员加入本条产品线
            </h2>
            <p className="mt-1 text-[12px] leading-5 text-muted">
              生成一条邀请链接，发给同事即可。链接 7 天内有效，可随时撤销。对方如果已有账号，
              登录后打开链接直接加入，不需要重新注册。
            </p>
          </div>
          <button type="button" className="button-quiet px-2" onClick={onClose} aria-label="关闭">
            <X size={15} />
          </button>
        </div>

        <form
          className="mt-5 space-y-4"
          onSubmit={(event) => {
            event.preventDefault();
            mutation.mutate();
          }}
        >
          <div>
            <label className="field-label" htmlFor="invite-email">
              对方邮箱
            </label>
            <input
              id="invite-email"
              className="field"
              type="email"
              required
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              placeholder="teammate@example.com"
            />
          </div>
          <div>
            <label className="field-label" htmlFor="invite-role">
              角色（只在这条产品线内生效）
            </label>
            <select
              id="invite-role"
              className="field"
              value={role}
              onChange={(event) => setRole(event.target.value as Role)}
            >
              {roles.map((item) => (
                <option key={item.value} value={item.value}>
                  {item.label} · {item.description}
                </option>
              ))}
            </select>
          </div>
          <div className="flex justify-end gap-2 pt-1">
            <button type="button" className="button-secondary" onClick={onClose}>
              取消
            </button>
            <button type="submit" className="button-primary" disabled={mutation.isPending}>
              <UserPlus size={15} />
              {mutation.isPending ? "正在生成…" : "生成邀请链接"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

function InviteLinkCard({
  invitation,
  onClose,
}: {
  invitation: Invitation;
  onClose: () => void;
}) {
  const { showToast } = useToast();
  const [copied, setCopied] = useState(false);
  const url = invitation.invite_path
    ? `${window.location.origin}${invitation.invite_path}`
    : "";

  async function copy() {
    try {
      await navigator.clipboard.writeText(url);
      setCopied(true);
      showToast("邀请链接已复制", "success");
    } catch {
      showToast("无法访问剪贴板，请手动选择链接复制", "error");
    }
  }

  return (
    <div className="fixed inset-0 z-40 grid place-items-center bg-ink/25 px-4 py-8">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="invite-link-title"
        className="panel w-full max-w-[480px] p-5 sm:p-6"
      >
        <div className="flex items-start justify-between gap-4">
          <div>
            <h2 id="invite-link-title" className="text-[16px] font-medium">
              把链接发给对方
            </h2>
            <p className="mt-1 text-[12px] leading-5 text-muted">
              {invitation.email} 打开这条链接后，会以「{invitation.role_label}」身份加入
              本条产品线。
              {invitation.existing_account
                ? "该邮箱已有账号，登录后直接加入，不需要重设密码。"
                : "首次加入时需要设置密码。"}
            </p>
          </div>
          <button type="button" className="button-quiet px-2" onClick={onClose} aria-label="关闭">
            <X size={15} />
          </button>
        </div>

        <div className="mt-4 rounded-[8px] border border-line bg-canvas px-3 py-2.5">
          <p className="break-all font-mono text-[11.5px] leading-5 text-muted">{url}</p>
        </div>

        <div className="mt-4 flex justify-end gap-2">
          <button type="button" className="button-secondary" onClick={onClose}>
            稍后处理
          </button>
          <button type="button" className="button-primary" onClick={copy}>
            {copied ? <Check size={15} /> : <Copy size={15} />}
            {copied ? "已复制" : "复制链接"}
          </button>
        </div>
      </div>
    </div>
  );
}

function OpenWorkspaceDialog({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (result: WorkspaceCreated) => void;
}) {
  const { showToast } = useToast();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [ownerEmail, setOwnerEmail] = useState("");

  const mutation = useMutation({
    mutationFn: () =>
      api.openWorkspace({
        name: name.trim(),
        description: description.trim(),
        owner_email: ownerEmail.trim() || null,
      }),
    onSuccess: (result) => onCreated(result),
    onError: (error) => showToast(getErrorMessage(error), "error"),
  });

  return (
    <div className="fixed inset-0 z-40 grid place-items-center bg-ink/25 px-4 py-8">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="open-workspace-title"
        className="panel w-full max-w-[480px] p-5 sm:p-6"
      >
        <div className="flex items-start justify-between gap-4">
          <div>
            <h2 id="open-workspace-title" className="text-[16px] font-medium">
              开通 Agent 产品线
            </h2>
            <p className="mt-1 text-[12px] leading-5 text-muted">
              一条产品线对应一个 Agent 产品所需的知识库，资料、成员、交付记录彼此隔离。
            </p>
          </div>
          <button type="button" className="button-quiet px-2" onClick={onClose} aria-label="关闭">
            <X size={15} />
          </button>
        </div>

        <form
          className="mt-5 space-y-4"
          onSubmit={(event) => {
            event.preventDefault();
            mutation.mutate();
          }}
        >
          <div>
            <label className="field-label" htmlFor="workspace-name">
              产品线名称
            </label>
            <input
              id="workspace-name"
              className="field"
              required
              minLength={2}
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="例如：旅伴 Agent"
            />
          </div>
          <div>
            <label className="field-label" htmlFor="workspace-desc">
              这个 Agent 要用什么知识
            </label>
            <textarea
              id="workspace-desc"
              className="field min-h-[72px] py-2"
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              placeholder="例如：5A 景区讲解词、展馆藏品说明、游客常见问题"
            />
          </div>
          <div>
            <label className="field-label" htmlFor="workspace-owner">
              数据团队负责人邮箱（可选）
            </label>
            <input
              id="workspace-owner"
              className="field"
              type="email"
              value={ownerEmail}
              onChange={(event) => setOwnerEmail(event.target.value)}
              placeholder="负责人不存在账号时会生成邀请链接"
            />
            <p className="mt-1.5 text-[11px] leading-5 text-muted">
              不填则由你兼任管理员，开通后可在成员页把负责人加上。
            </p>
          </div>
          <div className="flex justify-end gap-2 pt-1">
            <button type="button" className="button-secondary" onClick={onClose}>
              取消
            </button>
            <button type="submit" className="button-primary" disabled={mutation.isPending}>
              <Plus size={15} />
              {mutation.isPending ? "正在开通…" : "开通产品线"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

function MemberRow({
  member,
  canManage,
  onChangeRole,
  onRemove,
  busy,
}: {
  member: Member;
  canManage: boolean;
  onChangeRole: (role: Role) => void;
  onRemove: () => void;
  busy: boolean;
}) {
  const initial = member.name.trim().slice(0, 1) || member.email.slice(0, 1);

  return (
    <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-4 border-b border-line px-4 py-3.5 last:border-b-0 md:grid-cols-[minmax(0,1.6fr)_140px_140px_auto]">
      <div className="flex min-w-0 items-center gap-3">
        <span className="grid size-8 shrink-0 place-items-center rounded-full bg-accent-soft text-[12px] font-medium text-accent-strong">
          {initial}
        </span>
        <div className="min-w-0">
          <p className="flex items-center gap-1.5 truncate text-[13px] font-medium">
            {member.name}
            {member.is_self && <span className="text-[11px] text-faint">（你）</span>}
            {!member.is_active && <span className="text-[11px] text-faint">· 已停用</span>}
          </p>
          <p className="truncate text-[11.5px] text-muted">{member.email}</p>
        </div>
      </div>

      <div className="col-span-2 md:col-span-1">
        {canManage && !member.is_self && member.is_active ? (
          <select
            aria-label={`调整 ${member.name} 的角色`}
            className="field h-8 py-0 text-[12px]"
            value={member.role}
            disabled={busy}
            onChange={(event) => onChangeRole(event.target.value as Role)}
          >
            <option value="owner">管理员</option>
            <option value="editor">编辑</option>
            <option value="reviewer">审核</option>
            <option value="viewer">只读</option>
          </select>
        ) : (
          <PlainBadge tone={roleTone[member.role] ?? "neutral"}>{member.role_label}</PlainBadge>
        )}
      </div>

      <div className="hidden text-[11.5px] text-muted md:block">
        {member.other_workspaces > 0
          ? `还在 ${member.other_workspaces} 条产品线`
          : member.last_login_at
            ? `最近登录 ${formatDate(member.last_login_at)}`
            : "尚未登录"}
      </div>

      <div className="flex items-center justify-end">
        {canManage && !member.is_self && member.is_active && (
          <button
            type="button"
            className="button-quiet px-2 text-[12px] text-danger"
            onClick={onRemove}
            disabled={busy}
          >
            移除
          </button>
        )}
      </div>
    </div>
  );
}

function WorkspaceCard({ line }: { line: WorkspaceDetail }) {
  return (
    <div
      className={`rounded-[10px] border px-3.5 py-3 ${
        line.role === "owner" ? "border-accent/30 bg-accent-soft/60" : "border-line bg-canvas"
      }`}
    >
      <div className="flex items-start justify-between gap-2">
        <p className="min-w-0 truncate text-[13px] font-medium">{line.name}</p>
        <PlainBadge tone={roleTone[line.role] ?? "neutral"}>{line.role_label}</PlainBadge>
      </div>
      <p className="mt-1 line-clamp-2 min-h-[32px] text-[11.5px] leading-4 text-muted">
        {line.description || "还没有写这条产品线要用什么知识"}
      </p>
      <p className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-faint">
        <span>{line.member_count} 人</span>
        <span aria-hidden="true">·</span>
        <span>{line.batch_count} 个批次</span>
        <span aria-hidden="true">·</span>
        <span>{line.unit_count} 条知识</span>
        {line.open_issues > 0 && (
          <>
            <span aria-hidden="true">·</span>
            <span className="text-warning">{line.open_issues} 条待确认</span>
          </>
        )}
      </p>
    </div>
  );
}

export function MembersPage() {
  const { account, can } = useAuth();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const canManage = can("member:manage");
  const isPlatformAdmin = Boolean(account?.user.is_platform_admin);

  const [inviteOpen, setInviteOpen] = useState(false);
  const [createdInvitation, setCreatedInvitation] = useState<Invitation | null>(null);
  const [openLine, setOpenLine] = useState(false);
  const [openedResult, setOpenedResult] = useState<WorkspaceCreated | null>(null);

  const membersQuery = useQuery({ queryKey: ["members"], queryFn: api.listMembers });
  const rolesQuery = useQuery({ queryKey: ["member-roles"], queryFn: api.listRoles });
  const workspacesQuery = useQuery({ queryKey: ["workspaces"], queryFn: api.listWorkspaces });
  const invitationsQuery = useQuery({
    queryKey: ["invitations"],
    queryFn: api.listInvitations,
    enabled: canManage,
  });

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["members"] });
    void queryClient.invalidateQueries({ queryKey: ["invitations"] });
    void queryClient.invalidateQueries({ queryKey: ["workspaces"] });
  };

  const roleMutation = useMutation({
    mutationFn: (input: { memberId: string; role: Role }) =>
      api.updateMemberRole(input.memberId, input.role),
    onSuccess: (member) => {
      showToast(`${member.name} 现在是「${member.role_label}」`, "success");
      refresh();
    },
    onError: (error) => showToast(getErrorMessage(error), "error"),
  });

  const removeMutation = useMutation({
    mutationFn: (memberId: string) => api.removeMember(memberId),
    onSuccess: (member) => {
      showToast(
        member.other_workspaces > 0
          ? `已把 ${member.name} 移出本条产品线，他在其他产品线的身份不变`
          : `已移除 ${member.name}，其登录会话同时失效`,
        "success",
      );
      refresh();
    },
    onError: (error) => showToast(getErrorMessage(error), "error"),
  });

  const revokeMutation = useMutation({
    mutationFn: (invitationId: string) => api.revokeInvitation(invitationId),
    onSuccess: () => {
      showToast("邀请已撤销", "info");
      refresh();
    },
    onError: (error) => showToast(getErrorMessage(error), "error"),
  });

  if (membersQuery.isPending || rolesQuery.isPending) {
    return <PageSkeleton rows={4} />;
  }
  if (membersQuery.isError) {
    return (
      <ErrorState
        message={getErrorMessage(membersQuery.error)}
        onRetry={() => void membersQuery.refetch()}
      />
    );
  }

  const members = membersQuery.data ?? [];
  const roles = (rolesQuery.data ?? []).filter((role) => role.value !== "owner");
  const invitations = invitationsQuery.data ?? [];
  const lines = workspacesQuery.data ?? [];
  const busy = roleMutation.isPending || removeMutation.isPending;

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="eyebrow">Agent 产品线</p>
          <h1 className="mt-2 text-[24px] font-medium tracking-[-0.02em]">成员与权限</h1>
          <p className="mt-1.5 max-w-2xl text-[13px] leading-6 text-muted">
            {account?.workspace.name} · {members.length} 位成员。角色只在这条产品线内生效，
            同一个人可以在别的产品线担任不同角色。
          </p>
        </div>
        {canManage && (
          <button type="button" className="button-primary" onClick={() => setInviteOpen(true)}>
            <UserPlus size={15} />
            邀请成员
          </button>
        )}
      </header>

      <section className="panel p-4 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Stack size={15} className="text-muted" />
            <h2 className="text-[13px] font-medium">
              {isPlatformAdmin ? "全部 Agent 产品线" : "我参与的产品线"}
            </h2>
          </div>
          {isPlatformAdmin && (
            <button type="button" className="button-secondary" onClick={() => setOpenLine(true)}>
              <Plus size={14} />
              开通产品线
            </button>
          )}
        </div>
        <p className="mt-1.5 text-[11.5px] leading-5 text-muted">
          每条产品线是一个独立的知识库：资料、成员、交付记录互不可见。
          {isPlatformAdmin
            ? "平台管理员可以看到全部产品线并切换进去排障。"
            : "需要加入新的产品线，请联系平台管理员或该产品线的管理员。"}
        </p>
        {lines.length === 0 ? (
          <p className="mt-3 text-[12px] text-faint">还没有可用的产品线。</p>
        ) : (
          <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {lines.map((line) => (
              <WorkspaceCard key={line.id} line={line} />
            ))}
          </div>
        )}
      </section>

      <section className="panel p-4 sm:p-5">
        <div className="flex items-center gap-2">
          <ShieldCheck size={15} className="text-muted" />
          <h2 className="text-[13px] font-medium">角色分工</h2>
        </div>
        <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
          {roleSummary.map((item) => (
            <div key={item.label} className="rounded-[8px] border border-line bg-canvas px-3 py-2.5">
              <p className="text-[12.5px] font-medium">{item.label}</p>
              <p className="mt-1 text-[11.5px] leading-5 text-muted">{item.detail}</p>
            </div>
          ))}
        </div>
        {!canManage && (
          <p className="mt-3 text-[11.5px] text-muted">
            你在本条产品线的角色是「{account?.user.role_label}」，可以查看成员，
            但不能调整角色或移除成员。
          </p>
        )}
      </section>

      <section className="panel overflow-hidden">
        <div className="flex items-center justify-between gap-3 border-b border-line px-4 py-3">
          <h2 className="text-[13px] font-medium">{account?.workspace.name} 的成员</h2>
          <span className="text-[11.5px] text-faint">{members.length} 人</span>
        </div>
        <div>
          {members.map((member) => (
            <MemberRow
              key={member.id}
              member={member}
              canManage={canManage}
              busy={busy}
              onChangeRole={(role) => roleMutation.mutate({ memberId: member.id, role })}
              onRemove={() => removeMutation.mutate(member.id)}
            />
          ))}
        </div>
      </section>

      {canManage && (
        <section className="panel overflow-hidden">
          <div className="flex items-center justify-between gap-3 border-b border-line px-4 py-3">
            <h2 className="text-[13px] font-medium">待接受的邀请</h2>
            <span className="text-[11.5px] text-faint">{invitations.length} 条</span>
          </div>
          {invitations.length === 0 ? (
            <EmptyState
              title="没有待接受的邀请"
              description="邀请链接会出现在这里，对方接受后自动转入成员列表。"
            />
          ) : (
            <ul>
              {invitations.map((invitation) => (
                <li
                  key={invitation.id}
                  className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-4 py-3 last:border-b-0"
                >
                  <div className="flex min-w-0 items-center gap-3">
                    <EnvelopeSimple size={15} className="shrink-0 text-muted" />
                    <div className="min-w-0">
                      <p className="truncate text-[13px]">{invitation.email}</p>
                      <p className="text-[11.5px] text-muted">
                        {invitation.role_label} · {invitation.invited_by_name ?? "管理员"} 邀请 ·{" "}
                        {formatDate(invitation.expires_at)} 前有效
                        {invitation.existing_account && " · 已有账号，登录后加入"}
                      </p>
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    {invitation.invite_path && (
                      <button
                        type="button"
                        className="button-quiet text-[12px]"
                        onClick={() => setCreatedInvitation(invitation)}
                      >
                        <Copy size={13} />
                        查看链接
                      </button>
                    )}
                    <button
                      type="button"
                      className="button-quiet text-[12px] text-danger"
                      onClick={() => revokeMutation.mutate(invitation.id)}
                      disabled={revokeMutation.isPending}
                    >
                      撤销
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      <p className="text-[11.5px] text-faint">
        一个人只有一个账号，可以同时属于多条产品线；切换产品线在右上角的账号菜单里，
        不需要重新登录。
      </p>

      {inviteOpen && (
        <InviteDialog
          roles={roles.map((role) => ({
            value: role.value,
            label: role.label,
            description: role.description,
          }))}
          onClose={() => setInviteOpen(false)}
          onCreated={(invitation) => {
            setInviteOpen(false);
            setCreatedInvitation(invitation);
            refresh();
          }}
        />
      )}

      {createdInvitation && (
        <InviteLinkCard
          invitation={createdInvitation}
          onClose={() => setCreatedInvitation(null)}
        />
      )}

      {openLine && (
        <OpenWorkspaceDialog
          onClose={() => setOpenLine(false)}
          onCreated={(result) => {
            setOpenLine(false);
            setOpenedResult(result);
            refresh();
          }}
        />
      )}

      {openedResult && (
        <div className="fixed inset-0 z-40 grid place-items-center bg-ink/25 px-4 py-8">
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="opened-title"
            className="panel w-full max-w-[480px] p-5 sm:p-6"
          >
            <div className="flex items-start justify-between gap-4">
              <div>
                <h2 id="opened-title" className="text-[16px] font-medium">
                  {openedResult.workspace.name} 已开通
                </h2>
                <p className="mt-1 text-[12px] leading-5 text-muted">{openedResult.message}</p>
              </div>
              <button
                type="button"
                className="button-quiet px-2"
                onClick={() => setOpenedResult(null)}
                aria-label="关闭"
              >
                <X size={15} />
              </button>
            </div>
            {openedResult.owner_invite_path && (
              <div className="mt-4 rounded-[8px] border border-line bg-canvas px-3 py-2.5">
                <p className="break-all font-mono text-[11.5px] leading-5 text-muted">
                  {window.location.origin}
                  {openedResult.owner_invite_path}
                </p>
              </div>
            )}
            <p className="mt-3 text-[11.5px] leading-5 text-muted">
              切换过去就能开始建批次：右上角账号菜单 → Agent 产品线。
            </p>
            <div className="mt-4 flex justify-end">
              <button
                type="button"
                className="button-primary"
                onClick={() => setOpenedResult(null)}
              >
                知道了
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
