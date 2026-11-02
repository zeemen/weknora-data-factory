import { useQuery } from "@tanstack/react-query";
import { ArrowRight, EnvelopeSimple } from "@phosphor-icons/react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ErrorState, PageSkeleton } from "../components/Feedback";
import { useToast } from "../components/Toast";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { getErrorMessage } from "../lib/format";

export function InvitePage() {
  const { token = "" } = useParams();
  const navigate = useNavigate();
  const { acceptInvite, account } = useAuth();
  const { showToast } = useToast();

  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);

  const previewQuery = useQuery({
    queryKey: ["invitation", token],
    queryFn: () => api.previewInvitation(token),
    retry: false,
  });

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    setError("");
    if (password !== confirm) {
      setError("两次输入的密码不一致");
      return;
    }
    setPending(true);
    try {
      await acceptInvite(token, { name: name.trim() || undefined, password });
      showToast("已加入产品线", "success");
      navigate("/", { replace: true });
    } catch (unknownError) {
      setError(getErrorMessage(unknownError));
    } finally {
      setPending(false);
    }
  }

  async function handleJoinExisting() {
    setError("");
    setPending(true);
    try {
      // 已有账号不再设密码：后端按登录身份加一条成员资格。
      await acceptInvite(token, { password: "" });
      showToast("已加入产品线", "success");
      navigate("/", { replace: true });
    } catch (unknownError) {
      setError(getErrorMessage(unknownError));
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="flex min-h-[100dvh] items-center justify-center bg-canvas px-4 py-10">
      <div className="w-full max-w-[430px]">
        <div className="mb-6 flex items-center gap-2.5">
          <div className="grid size-8 place-items-center rounded-[9px] bg-accent text-white">
            <svg width="18" height="18" viewBox="0 0 20 20" fill="none" aria-hidden="true">
              <path d="M4.5 4.25H9.75L10 16H4.5V4.25Z" stroke="currentColor" strokeWidth="1.4" />
              <path d="M10 16L15.5 5" stroke="currentColor" strokeWidth="1.4" />
              <path d="M10 8.25L13.2 4.5" stroke="currentColor" strokeWidth="1.4" />
            </svg>
          </div>
          <span className="text-[16px] font-medium tracking-[-0.02em]">知识加工台</span>
        </div>

        {previewQuery.isPending && <PageSkeleton rows={2} />}

        {previewQuery.isError && (
          <ErrorState message={getErrorMessage(previewQuery.error)} />
        )}

        {previewQuery.isSuccess && (
          <div className="panel p-6 sm:p-7">
            <p className="eyebrow">Agent 产品线邀请</p>
            <h1 className="mt-2 text-[19px] font-medium tracking-[-0.01em]">
              加入 {previewQuery.data.workspace_name}
            </h1>
            <p className="mt-2 text-[12.5px] leading-6 text-muted">
              {previewQuery.data.invited_by_name ?? "产品线管理员"} 邀请你以「
              {previewQuery.data.role_label}」身份加入。
              {previewQuery.data.existing_account
                ? "你的邮箱已经有账号，登录后直接加入，不需要重新设置密码。"
                : "设置密码后即可开始。"}
            </p>

            <div className="mt-4 flex items-center gap-2 rounded-[8px] border border-line bg-canvas px-3 py-2">
              <EnvelopeSimple size={14} className="shrink-0 text-muted" />
              <span className="truncate text-[12.5px]">{previewQuery.data.email}</span>
            </div>

            {previewQuery.data.existing_account ? (
              <div className="mt-5 space-y-4">
                {account?.user.email === previewQuery.data.email ? (
                  <button
                    type="button"
                    className="button-primary w-full"
                    onClick={() => void handleJoinExisting()}
                    disabled={pending}
                  >
                    {pending ? "正在加入…" : `以 ${account.user.name} 的身份加入`}
                    {!pending && <ArrowRight size={15} />}
                  </button>
                ) : (
                  <>
                    <p className="rounded-[8px] border border-line bg-canvas px-3 py-2 text-[12px] leading-5 text-muted">
                      请先用这个邮箱的账号登录，再打开这条邀请链接。
                    </p>
                    <Link to="/login" className="button-primary w-full justify-center">
                      去登录
                      <ArrowRight size={15} />
                    </Link>
                  </>
                )}
                {error && (
                  <p
                    className="rounded-[8px] border border-danger/25 bg-danger-soft px-3 py-2 text-[12px] leading-5 text-danger"
                    role="alert"
                  >
                    {error}
                  </p>
                )}
              </div>
            ) : (
              <form className="mt-5 space-y-4" onSubmit={handleSubmit}>
                <div>
                  <label className="field-label" htmlFor="invite-name">
                    你的称呼 <span className="text-faint">（可选）</span>
                  </label>
                  <input
                    id="invite-name"
                    className="field"
                    value={name}
                    onChange={(event) => setName(event.target.value)}
                    placeholder="例如：教研组 · 王老师"
                    maxLength={80}
                  />
                </div>
                <div>
                  <label className="field-label" htmlFor="invite-password">
                    设置密码
                  </label>
                  <input
                    id="invite-password"
                    className="field"
                    type="password"
                    autoComplete="new-password"
                    value={password}
                    onChange={(event) => setPassword(event.target.value)}
                    placeholder="至少 8 位，含字母和数字"
                    minLength={8}
                    required
                  />
                </div>
                <div>
                  <label className="field-label" htmlFor="invite-confirm">
                    确认密码
                  </label>
                  <input
                    id="invite-confirm"
                    className="field"
                    type="password"
                    autoComplete="new-password"
                    value={confirm}
                    onChange={(event) => setConfirm(event.target.value)}
                    placeholder="再输入一次"
                    minLength={8}
                    required
                  />
                </div>

                {error && (
                  <p
                    className="rounded-[8px] border border-danger/25 bg-danger-soft px-3 py-2 text-[12px] leading-5 text-danger"
                    role="alert"
                  >
                    {error}
                  </p>
                )}

                <button type="submit" className="button-primary w-full" disabled={pending}>
                  {pending ? "正在加入…" : "加入产品线"}
                  {!pending && <ArrowRight size={15} />}
                </button>
              </form>
            )}
          </div>
        )}

        <p className="mt-5 text-center text-[11.5px] text-faint">
          已经有账号？
          <Link
            to="/login"
            className="ml-1 underline decoration-line-strong underline-offset-2 hover:text-ink"
          >
            直接登录
          </Link>
        </p>
      </div>
    </div>
  );
}
