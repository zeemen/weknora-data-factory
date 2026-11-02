import {
  Books,
  CaretDown,
  Check,
  Database,
  FolderSimple,
  Queue,
  SignOut,
  SquaresFour,
  UsersThree,
} from "@phosphor-icons/react";
import { useQueryClient } from "@tanstack/react-query";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useEffect, useState } from "react";
import { useToast } from "./Toast";
import { useAuth } from "../lib/auth";
import { getErrorMessage } from "../lib/format";

const navItems = [
  { to: "/", label: "首页", icon: SquaresFour, end: true },
  { to: "/tasks", label: "数据任务", icon: Queue },
  { to: "/assets", label: "数据资产", icon: Books },
  { to: "/sources", label: "数据源", icon: FolderSimple },
  { to: "/knowledge-bases", label: "知识库", icon: Database },
];

function BrandMark() {
  return (
    <div className="grid size-8 shrink-0 place-items-center rounded-[9px] bg-accent text-white">
      <svg width="18" height="18" viewBox="0 0 20 20" fill="none" aria-hidden="true">
        <path d="M4.5 4.25H9.75L10 16H4.5V4.25Z" stroke="currentColor" strokeWidth="1.4" />
        <path d="M10 16L15.5 5" stroke="currentColor" strokeWidth="1.4" />
        <path d="M10 8.25L13.2 4.5" stroke="currentColor" strokeWidth="1.4" />
      </svg>
    </div>
  );
}

export function AppShell() {
  const location = useLocation();
  const navigate = useNavigate();
  const { account, logout, switchWorkspace } = useAuth();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const [menuOpen, setMenuOpen] = useState(false);
  const [switching, setSwitching] = useState(false);

  useEffect(() => {
    window.scrollTo({ top: 0, behavior: "instant" });
  }, [location.pathname]);

  useEffect(() => {
    setMenuOpen(false);
  }, [location.pathname]);

  const initial = (account?.workspace.name || account?.user.name || "知").trim().slice(0, 1);
  const lines = account?.workspaces ?? [];

  async function handleLogout() {
    await logout();
    showToast("已退出登录", "info");
    navigate("/login", { replace: true });
  }

  async function handleSwitch(workspaceId: string) {
    if (switching) return;
    setSwitching(true);
    try {
      await switchWorkspace(workspaceId);
      // 换了一条产品线，列表里的批次、成员、资产全都换了对象，
      // 不清缓存会把上一条线的数据继续显示出来。
      await queryClient.invalidateQueries();
      setMenuOpen(false);
      showToast("已切换 Agent 产品线", "info");
      navigate("/", { replace: true });
    } catch (error) {
      showToast(getErrorMessage(error), "error");
    } finally {
      setSwitching(false);
    }
  }

  return (
    <div className="min-h-[100dvh] bg-canvas">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-3 focus:z-50 focus:rounded-md focus:bg-surface focus:px-4 focus:py-2"
      >
        跳到主要内容
      </a>
      <header className="sticky top-0 z-30 border-b border-line bg-canvas/95">
        <div className="mx-auto flex min-h-16 max-w-[1240px] flex-wrap items-center gap-x-8 gap-y-2 px-4 py-2.5 md:px-6 lg:flex-nowrap">
          <div className="flex min-w-0 items-center gap-8">
            <NavLink to="/" className="flex items-center gap-2.5" aria-label="知识加工台首页">
              <BrandMark />
              <span className="text-[16px] font-medium tracking-[-0.02em]">知识加工台</span>
            </NavLink>
            <nav className="hidden items-center gap-1 lg:flex" aria-label="主导航">
              {navItems.map((item) => {
                const Icon = item.icon;
                return (
                  <NavLink
                    key={item.to}
                    to={item.to}
                    end={item.end}
                    className={({ isActive }) =>
                      `inline-flex items-center gap-1.5 rounded-lg px-3 py-2 text-[13px] transition-colors ${
                        isActive
                          ? "bg-accent-soft font-medium text-accent-strong"
                          : "text-muted hover:bg-surface hover:text-ink"
                      }`
                    }
                  >
                    <Icon size={16} />
                    {item.label}
                  </NavLink>
                );
              })}
            </nav>
          </div>
          <div className="ml-auto flex items-center gap-3">
            <div className="relative">
              <button
                type="button"
                onClick={() => setMenuOpen((open) => !open)}
                aria-expanded={menuOpen}
                aria-haspopup="menu"
                className="flex max-w-[220px] items-center gap-2 rounded-lg border border-line bg-surface py-1 pl-1 pr-2 transition-colors hover:border-line-strong"
              >
                <span className="grid size-6 shrink-0 place-items-center rounded-full bg-accent-soft text-[11px] font-medium text-accent-strong">
                  {initial}
                </span>
                <span className="min-w-0 truncate text-[12px] text-muted">
                  {account?.workspace.name ?? "工作区"}
                </span>
                <CaretDown size={11} className="shrink-0 text-faint" />
              </button>

              {menuOpen && (
                <>
                  <button
                    type="button"
                    aria-hidden="true"
                    tabIndex={-1}
                    className="fixed inset-0 z-10 cursor-default"
                    onClick={() => setMenuOpen(false)}
                  />
                  <div
                    role="menu"
                    className="absolute right-0 z-20 mt-1.5 w-[272px] rounded-[10px] border border-line bg-surface p-1.5"
                  >
                    <div className="px-2.5 py-2">
                      <p className="truncate text-[13px] font-medium">{account?.user.name}</p>
                      <p className="mt-0.5 truncate text-[11px] text-muted">{account?.user.email}</p>
                      <p className="mt-1.5 flex items-center gap-1.5 text-[11px] text-faint">
                        <span className="size-1.5 rounded-full bg-accent" aria-hidden="true" />
                        {account?.workspace.name}
                        <span>·</span>
                        {account?.user.role_label ?? "成员"}
                      </p>
                    </div>
                    <div className="my-1 h-px bg-line" />
                    {lines.length > 0 && (
                      <div className="px-1 pb-0.5">
                        <p className="px-1.5 pb-1 pt-1 text-[10.5px] uppercase tracking-[0.08em] text-faint">
                          Agent 产品线
                        </p>
                        <ul className="space-y-0.5">
                          {lines.map((line) => (
                            <li key={line.id}>
                              <button
                                type="button"
                                role="menuitem"
                                disabled={line.is_current || switching}
                                onClick={() => void handleSwitch(line.id)}
                                aria-current={line.is_current ? "true" : undefined}
                                className={`flex w-full items-center gap-2 rounded-[7px] px-1.5 py-1.5 text-left text-[12px] transition-colors ${
                                  line.is_current
                                    ? "bg-accent-soft text-accent-strong"
                                    : "text-ink hover:bg-canvas"
                                }`}
                              >
                                <span className="grid size-3.5 shrink-0 place-items-center">
                                  {line.is_current ? (
                                    <Check size={11} />
                                  ) : (
                                    <span className="size-1.5 rounded-full bg-line-strong" />
                                  )}
                                </span>
                                <span className="min-w-0 flex-1 truncate">{line.name}</span>
                                <span className="shrink-0 text-[10.5px] text-faint">
                                  {line.is_member ? line.role_label : "平台视角"}
                                </span>
                              </button>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                    <div className="my-1 h-px bg-line" />
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => navigate("/members")}
                      className="button-quiet w-full justify-start"
                    >
                      <UsersThree size={14} />
                      成员与权限
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      onClick={handleLogout}
                      className="button-quiet w-full justify-start"
                    >
                      <SignOut size={14} />
                      退出登录
                    </button>
                  </div>
                </>
              )}
            </div>
          </div>
          <nav
            className="flex w-full items-center gap-1 overflow-x-auto pb-0.5 lg:hidden"
            aria-label="移动端主导航"
          >
            {navItems.map((item) => {
              const Icon = item.icon;
              return (
                <NavLink
                  key={item.to}
                  to={item.to}
                  end={item.end}
                  className={({ isActive }) =>
                    `inline-flex shrink-0 items-center gap-1.5 rounded-lg px-3 py-1.5 text-[12px] ${
                      isActive
                        ? "bg-accent-soft font-medium text-accent-strong"
                        : "text-muted hover:text-ink"
                    }`
                  }
                >
                  <Icon size={15} />
                  {item.label}
                </NavLink>
              );
            })}
          </nav>
        </div>
      </header>

      <main id="main-content" className="mx-auto w-full max-w-[1240px] px-4 py-7 md:px-6 md:py-9">
        <Outlet />
      </main>

      <footer className="mx-auto flex w-full max-w-[1240px] items-center justify-between gap-4 px-4 py-8 text-[11px] text-faint md:px-6">
        <span>知识加工台 · 让 Agent 用上可靠的知识</span>
        <span>基于 WeKnora 构建</span>
      </footer>
    </div>
  );
}
