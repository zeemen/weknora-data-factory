import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { AUTH_EXPIRED_EVENT, ApiError, api } from "./api";
import type { AuthState, Permission, RegisterPayload } from "./types";

interface AuthContextValue {
  account: AuthState | null;
  ready: boolean;
  /** 权限只用于收敛按钮，真正的拦截在后端。 */
  can: (permission: Permission) => boolean;
  login: (email: string, password: string) => Promise<void>;
  register: (payload: RegisterPayload) => Promise<void>;
  demoLogin: () => Promise<void>;
  acceptInvite: (token: string, payload: { name?: string; password: string }) => Promise<void>;
  /** 切换 Agent 产品线：不重新登录，只换当前所处的知识库。 */
  switchWorkspace: (workspaceId: string) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [account, setAccount] = useState<AuthState | null>(null);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    let alive = true;
    api
      .me()
      .then((state) => {
        if (alive) setAccount(state);
      })
      .catch((error: unknown) => {
        // 401 只说明还没登录，不需要打扰用户。
        if (!(error instanceof ApiError && error.status === 401)) {
          console.warn("无法读取登录状态", error);
        }
        if (alive) setAccount(null);
      })
      .finally(() => {
        if (alive) setReady(true);
      });
    return () => {
      alive = false;
    };
  }, []);

  useEffect(() => {
    const handleExpired = () => setAccount(null);
    window.addEventListener(AUTH_EXPIRED_EVENT, handleExpired);
    return () => window.removeEventListener(AUTH_EXPIRED_EVENT, handleExpired);
  }, []);

  const login = useCallback(async (email: string, password: string) => {
    setAccount(await api.login(email, password));
  }, []);

  const register = useCallback(async (payload: RegisterPayload) => {
    setAccount(await api.register(payload));
  }, []);

  const demoLogin = useCallback(async () => {
    setAccount(await api.demoLogin());
  }, []);

  const acceptInvite = useCallback(
    async (token: string, payload: { name?: string; password: string }) => {
      setAccount(await api.acceptInvitation(token, payload));
    },
    [],
  );

  const logout = useCallback(async () => {
    try {
      await api.logout();
    } finally {
      setAccount(null);
    }
  }, []);

  const switchWorkspace = useCallback(async (workspaceId: string) => {
    setAccount(await api.switchWorkspace(workspaceId));
  }, []);

  const can = useCallback(
    (permission: Permission) => Boolean(account?.permissions.includes(permission)),
    [account],
  );

  const value = useMemo(
    () => ({
      account,
      ready,
      can,
      login,
      register,
      demoLogin,
      acceptInvite,
      switchWorkspace,
      logout,
    }),
    [account, ready, can, login, register, demoLogin, acceptInvite, switchWorkspace, logout],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error("useAuth 必须在 AuthProvider 内使用");
  }
  return context;
}
