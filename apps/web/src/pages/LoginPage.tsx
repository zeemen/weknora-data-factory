import { ArrowRight, CheckCircle } from "@phosphor-icons/react";
import { useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { useToast } from "../components/Toast";
import { ApiError } from "../lib/api";
import { useAuth } from "../lib/auth";
import { getErrorMessage } from "../lib/format";

type Mode = "login" | "register";

const steps = [
  { title: "加资料", detail: "PDF、Word、Excel、PPT 直接拖进来，不用先整理格式。" },
  { title: "AI 处理", detail: "自动切分知识点、识别学科年级版本、检查缺漏。" },
  { title: "检查导入", detail: "低置信度逐条确认，通过后交付到 WeKnora 知识库。" },
];

export function LoginPage() {
  const { account, ready, login, register, demoLogin } = useAuth();
  const { showToast } = useToast();
  const navigate = useNavigate();
  const location = useLocation();
  const redirectTo = (location.state as { from?: string } | null)?.from ?? "/";

  const [mode, setMode] = useState<Mode>("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [workspaceName, setWorkspaceName] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [pending, setPending] = useState<Mode | "demo" | null>(null);
  const [error, setError] = useState("");

  if (ready && account) {
    return <Navigate to={redirectTo} replace />;
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    setError("");
    setPending(mode);
    try {
      if (mode === "login") {
        await login(email.trim(), password);
      } else {
        await register({
          email: email.trim(),
          password,
          workspace_name: workspaceName.trim(),
          name: displayName.trim() || undefined,
        });
      }
      showToast(mode === "login" ? "登录成功" : "工作区已创建", "success");
      navigate(redirectTo, { replace: true });
    } catch (unknownError) {
      setError(getErrorMessage(unknownError));
    } finally {
      setPending(null);
    }
  }

  async function handleDemo() {
    setError("");
    setPending("demo");
    try {
      await demoLogin();
      showToast("已进入示范工作区", "success");
      navigate("/", { replace: true });
    } catch (unknownError) {
      setError(
        unknownError instanceof ApiError && unknownError.status === 503
          ? "演示账号尚未初始化，请在下方用邮箱注册一个工作区。"
          : getErrorMessage(unknownError),
      );
    } finally {
      setPending(null);
    }
  }

  return (
    <div className="grid min-h-[100dvh] bg-canvas lg:grid-cols-[1.05fr_minmax(420px,540px)]">
      <section className="hidden flex-col justify-between border-r border-line bg-surface px-12 py-11 lg:flex">
        <div className="flex items-center gap-2.5">
          <div className="grid size-8 place-items-center rounded-[9px] bg-accent text-white">
            <svg width="18" height="18" viewBox="0 0 20 20" fill="none" aria-hidden="true">
              <path d="M4.5 4.25H9.75L10 16H4.5V4.25Z" stroke="currentColor" strokeWidth="1.4" />
              <path d="M10 16L15.5 5" stroke="currentColor" strokeWidth="1.4" />
              <path d="M10 8.25L13.2 4.5" stroke="currentColor" strokeWidth="1.4" />
            </svg>
          </div>
          <span className="text-[16px] font-medium tracking-[-0.02em]">知识加工台</span>
        </div>

        <div className="max-w-[440px]">
          <p className="eyebrow">Knowledge supply chain</p>
          <h1 className="mt-3 text-[30px] font-medium leading-[1.28] tracking-[-0.02em]">
            把机构的资料，
            <br />
            变成 Agent 敢用的知识。
          </h1>
          <p className="mt-4 text-[13px] leading-6 text-muted">
            不重复造知识库。这里只做一件事：把零散、格式混乱的原始资料，加工成分类清楚、
            来源可查、随时能交付给 WeKnora 的知识数据。
          </p>

          <ol className="mt-9 space-y-5">
            {steps.map((step, index) => (
              <li key={step.title} className="flex gap-3.5">
                <span className="mt-0.5 grid size-6 shrink-0 place-items-center rounded-full border border-line-strong text-[11px] font-medium text-muted">
                  {index + 1}
                </span>
                <div>
                  <p className="text-[13px] font-medium">{step.title}</p>
                  <p className="mt-0.5 text-[12px] leading-5 text-muted">{step.detail}</p>
                </div>
              </li>
            ))}
          </ol>
        </div>

        <p className="text-[11px] text-faint">
          基于腾讯 WeKnora 构建 · 资料按工作区隔离
        </p>
      </section>

      <section className="flex flex-col justify-center px-5 py-10 sm:px-8">
        <div className="mx-auto w-full max-w-[400px]">
          <div className="mb-7 flex items-center gap-2.5 lg:hidden">
            <div className="grid size-8 place-items-center rounded-[9px] bg-accent text-white">
              <svg width="18" height="18" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                <path d="M4.5 4.25H9.75L10 16H4.5V4.25Z" stroke="currentColor" strokeWidth="1.4" />
                <path d="M10 16L15.5 5" stroke="currentColor" strokeWidth="1.4" />
                <path d="M10 8.25L13.2 4.5" stroke="currentColor" strokeWidth="1.4" />
              </svg>
            </div>
            <span className="text-[15px] font-medium tracking-[-0.02em]">知识加工台</span>
          </div>

          <div className="panel p-6 sm:p-7">
            <div className="flex gap-1 rounded-[9px] border border-line bg-canvas p-1">
              {(["login", "register"] as Mode[]).map((item) => (
                <button
                  key={item}
                  type="button"
                  onClick={() => {
                    setMode(item);
                    setError("");
                  }}
                  className={`flex-1 rounded-[6px] px-3 py-2 text-[13px] transition-colors ${
                    mode === item
                      ? "border border-line bg-surface font-medium text-ink"
                      : "text-muted hover:text-ink"
                  }`}
                >
                  {item === "login" ? "登录" : "创建工作区"}
                </button>
              ))}
            </div>

            <h2 className="mt-6 text-[18px] font-medium tracking-[-0.01em]">
              {mode === "login" ? "继续上次的处理" : "给团队开一个工作区"}
            </h2>
            <p className="mt-1.5 text-[12px] text-muted">
              {mode === "login"
                ? "用注册邮箱登录，继续处理未完成的批次。"
                : "一个工作区就是一个独立的知识归属边界，资料彼此不可见。"}
            </p>

            <form className="mt-6 space-y-4" onSubmit={handleSubmit}>
              {mode === "register" && (
                <>
                  <div>
                    <label className="field-label" htmlFor="workspace">
                      工作区名称
                    </label>
                    <input
                      id="workspace"
                      className="field"
                      value={workspaceName}
                      onChange={(event) => setWorkspaceName(event.target.value)}
                      placeholder="例如：启明教育内容中心"
                      maxLength={120}
                      required
                    />
                  </div>
                  <div>
                    <label className="field-label" htmlFor="display-name">
                      你的称呼 <span className="text-faint">（可选）</span>
                    </label>
                    <input
                      id="display-name"
                      className="field"
                      value={displayName}
                      onChange={(event) => setDisplayName(event.target.value)}
                      placeholder="例如：教研组 · 王老师"
                      maxLength={80}
                    />
                  </div>
                </>
              )}

              <div>
                <label className="field-label" htmlFor="email">
                  邮箱
                </label>
                <input
                  id="email"
                  className="field"
                  type="email"
                  autoComplete="email"
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                  placeholder="you@example.com"
                  required
                />
              </div>

              <div>
                <label className="field-label" htmlFor="password">
                  密码
                </label>
                <input
                  id="password"
                  className="field"
                  type="password"
                  autoComplete={mode === "login" ? "current-password" : "new-password"}
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  placeholder={mode === "login" ? "输入密码" : "至少 8 位，含字母和数字"}
                  minLength={mode === "login" ? 1 : 8}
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

              <button type="submit" className="button-primary w-full" disabled={pending !== null}>
                {pending === mode ? "处理中…" : mode === "login" ? "登录" : "创建工作区并进入"}
                {pending === null && <ArrowRight size={15} />}
              </button>
            </form>

            <div className="my-5 flex items-center gap-3 text-[11px] text-faint">
              <span className="h-px flex-1 bg-line" />
              或者
              <span className="h-px flex-1 bg-line" />
            </div>

            <button
              type="button"
              className="button-secondary w-full"
              onClick={handleDemo}
              disabled={pending !== null}
            >
              <CheckCircle size={15} />
              {pending === "demo" ? "正在进入…" : "用演示账号体验"}
            </button>
            <p className="mt-3 text-center text-[11px] leading-5 text-faint">
              演示账号可直接看到一份已处理好的示例批次，不会影响你的真实数据。
            </p>
          </div>
        </div>
      </section>
    </div>
  );
}
