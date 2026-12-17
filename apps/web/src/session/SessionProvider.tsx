import { useQueryClient } from "@tanstack/react-query";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";

import {
  getSession,
  login as loginRequest,
  logout as logoutRequest,
  type Session,
} from "../api/session";
import { isProblemError, setProblemListener } from "../api/client";
import { newIdempotencyKey } from "../lib/utils";
import { LoadingState } from "../components/states";
import { LoginScreen } from "./LoginScreen";

export type SessionPhase =
  "loading" | "authenticated" | "password_required" | "logged_out" | "recovering" | "unavailable";

interface SessionContextValue {
  phase: SessionPhase;
  session: Session | null;
  csrfToken: string;
  errorMessage: string | null;
  logoutPending: boolean;
  login: (password: string) => Promise<void>;
  logout: () => Promise<void>;
  reconnect: () => Promise<void>;
  recoverAfterStreamInterruption: () => Promise<boolean>;
  clearQueryCache: () => void;
}

const SessionContext = createContext<SessionContextValue | null>(null);

export function useSession(): SessionContextValue {
  const value = useContext(SessionContext);
  if (value === null) {
    throw new Error("useSession must be used inside SessionProvider");
  }
  return value;
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [phase, setPhase] = useState<SessionPhase>("loading");
  const [session, setSession] = useState<Session | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [logoutPending, setLogoutPending] = useState(false);
  const recoveringRef = useRef(false);
  const logoutInFlightRef = useRef(false);

  const clearQueryCache = useCallback(() => {
    queryClient.clear();
  }, [queryClient]);

  const applySession = useCallback((next: Session) => {
    setSession(next);
    setErrorMessage(null);
    if (next.authenticated) {
      setPhase("authenticated");
    } else if (next.password_required) {
      setPhase("password_required");
    } else {
      setSession(null);
      setPhase("logged_out");
    }
  }, []);

  const load = useCallback(
    async (showLoading: boolean): Promise<boolean> => {
      if (showLoading) {
        setPhase("loading");
      }
      try {
        const next = await getSession();
        applySession(next);
        return next.authenticated;
      } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError") {
          throw error;
        }
        setErrorMessage(
          isProblemError(error)
            ? `${error.problem.title}：${error.message}`
            : "无法连接本地服务，请确认 Compose 服务已启动。",
        );
        setPhase("unavailable");
        return false;
      }
    },
    [applySession],
  );

  const recoverAfterAuthenticationLoss = useCallback(async () => {
    if (recoveringRef.current) {
      return false;
    }
    recoveringRef.current = true;
    clearQueryCache();
    setSession(null);
    setPhase("recovering");
    try {
      return await load(false);
    } finally {
      recoveringRef.current = false;
    }
  }, [clearQueryCache, load]);

  useEffect(() => {
    let active = true;
    void getSession()
      .then((next) => {
        if (active) {
          applySession(next);
        }
      })
      .catch(() => {
        if (active) {
          setErrorMessage("无法连接本地服务，请确认 Compose 服务已启动。");
          setPhase("unavailable");
        }
      });
    return () => {
      active = false;
    };
  }, [applySession]);

  useEffect(() => {
    setProblemListener((problem) => {
      if (problem.status === 401) {
        void recoverAfterAuthenticationLoss();
      } else if (
        problem.status === 403 &&
        problem.problem.code === "CSRF_REJECTED" &&
        !logoutInFlightRef.current &&
        !recoveringRef.current
      ) {
        // 刷新令牌，保留页面输入，交由用户决定是否重新提交。
        recoveringRef.current = true;
        void load(false).finally(() => {
          recoveringRef.current = false;
        });
      }
    });
    return () => setProblemListener(null);
  }, [load, recoverAfterAuthenticationLoss]);

  const login = useCallback(
    async (password: string) => {
      if (session === null || session.csrf_token.length === 0) {
        throw new Error("预认证会话尚未建立");
      }
      setErrorMessage(null);
      try {
        const next = await loginRequest(password, session.csrf_token);
        applySession(next);
      } catch (error) {
        if (isProblemError(error)) {
          setErrorMessage(
            error.rateLimited ? "登录失败次数过多，请稍后重试。" : `登录失败：${error.message}`,
          );
        } else {
          setErrorMessage("登录请求失败，请确认本地服务连接。");
        }
        throw error;
      }
    },
    [applySession, session],
  );

  const logout = useCallback(async () => {
    const current = session;
    if (current === null || logoutInFlightRef.current) {
      return;
    }
    logoutInFlightRef.current = true;
    setLogoutPending(true);
    setErrorMessage(null);
    try {
      await logoutRequest(current.csrf_token, newIdempotencyKey());
      clearQueryCache();
      setSession(null);
      setPhase("logged_out");
      setErrorMessage(null);
    } catch (error) {
      let confirmedLogout = false;
      try {
        const confirmed = await getSession();
        applySession(confirmed);
        if (!confirmed.authenticated) {
          clearQueryCache();
          setPhase(confirmed.password_required ? "password_required" : "logged_out");
          confirmedLogout = true;
        }
      } catch {
        // The server could not be queried; keep the authenticated state visible.
      }
      if (!confirmedLogout) {
        setErrorMessage("注销未被服务端确认，当前会话可能仍然有效。请重试或关闭浏览器。");
        throw error;
      }
    } finally {
      logoutInFlightRef.current = false;
      setLogoutPending(false);
    }
  }, [applySession, clearQueryCache, session]);

  const reconnect = useCallback(async () => {
    await load(true);
  }, [load]);

  const recoverAfterStreamInterruption = useCallback(async () => {
    try {
      const next = await getSession();
      applySession(next);
      if (!next.authenticated) {
        clearQueryCache();
      }
      return next.authenticated;
    } catch {
      return phase === "authenticated";
    }
  }, [applySession, clearQueryCache, phase]);

  const contextValue: SessionContextValue = {
    phase,
    session,
    csrfToken: session?.csrf_token ?? "",
    errorMessage,
    logoutPending,
    login,
    logout,
    reconnect,
    recoverAfterStreamInterruption,
    clearQueryCache,
  };

  if (phase === "loading" || phase === "recovering") {
    return (
      <main className="grid min-h-screen place-items-center bg-canvas p-6">
        <div className="w-full max-w-md">
          <LoadingState
            label={phase === "recovering" ? "正在重新验证会话" : "正在连接本地 FinIntel 服务"}
          />
        </div>
      </main>
    );
  }

  if (phase !== "authenticated") {
    return (
      <SessionContext.Provider value={contextValue}>
        <LoginScreen
          mode={phase}
          errorMessage={errorMessage}
          onLogin={login}
          onReconnect={reconnect}
        />
      </SessionContext.Provider>
    );
  }

  return <SessionContext.Provider value={contextValue}>{children}</SessionContext.Provider>;
}
