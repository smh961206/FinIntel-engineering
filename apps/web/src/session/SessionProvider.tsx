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
import { SessionLoading } from "../components/Loading";
import { LoginScreen } from "./LoginScreen";

export type SessionPhase =
  "loading" | "authenticated" | "password_required" | "logged_out" | "recovering" | "unavailable";

interface SessionContextValue {
  phase: SessionPhase;
  session: Session | null;
  csrfToken: string;
  isCurrentSession: () => boolean;
  errorMessage: string | null;
  logoutPending: boolean;
  login: (password: string) => Promise<void>;
  logout: () => Promise<void>;
  reconnect: () => Promise<void>;
  recoverAfterStreamInterruption: () => Promise<boolean>;
  clearQueryCache: () => void;
}

const SessionContext = createContext<SessionContextValue | null>(null);

type SessionCheck = "connect" | "unauthorized" | "csrf" | "stream";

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
  const pendingCheck = useRef<{ kind: SessionCheck; controller: AbortController } | null>(null);
  const authenticatedRef = useRef(false);
  // 清空 QueryClient 不会终止已发送写入的回调。只在会话结束时换代，
  // 同会话内切换应用标签或刷新 CSRF 令牌仍应接收原操作的结果。
  const activeGeneration = useRef(0);
  const [generation, setGeneration] = useState(0);
  const isCurrentSession = useCallback(
    () => authenticatedRef.current && activeGeneration.current === generation,
    [generation],
  );
  const logoutInFlightRef = useRef(false);

  const clearQueryCache = useCallback(() => {
    queryClient.clear();
  }, [queryClient]);

  const cancelCheck = useCallback(() => {
    pendingCheck.current?.controller.abort();
    pendingCheck.current = null;
  }, []);

  const applySession = useCallback(
    (next: Session | null) => {
      authenticatedRef.current = next?.authenticated === true;
      if (!authenticatedRef.current) {
        activeGeneration.current += 1;
        clearQueryCache();
      }
      setErrorMessage(null);
      if (next?.authenticated) {
        setGeneration(activeGeneration.current);
        setSession(next);
        setPhase("authenticated");
      } else if (next?.password_required) {
        setSession(next);
        setPhase("password_required");
      } else {
        setSession(null);
        setPhase("logged_out");
      }
    },
    [clearQueryCache],
  );

  const load = useCallback(
    async (kind: SessionCheck): Promise<boolean> => {
      const pending = pendingCheck.current?.kind;
      if (kind === "unauthorized" && pending !== "unauthorized") {
        // 注销在途时也立即撤下失权内容，后续核验由注销流程负责。
        applySession(null);
        setPhase("recovering");
      }
      // 断流只做后台检查，不能覆盖注销、失权重验或令牌刷新。
      if (
        logoutInFlightRef.current ||
        ((kind === "stream" || kind === "csrf") && pending && pending !== "stream") ||
        (kind === "unauthorized" && pending === "unauthorized")
      ) {
        return authenticatedRef.current;
      }
      cancelCheck();
      const controller = new AbortController();
      pendingCheck.current = { kind, controller };
      if (kind === "connect") {
        setPhase("loading");
      }
      try {
        const next = await getSession(controller.signal);
        if (controller.signal.aborted) return authenticatedRef.current;
        applySession(next);
        return next.authenticated;
      } catch (error) {
        if (controller.signal.aborted || kind === "stream") {
          return authenticatedRef.current;
        }
        setErrorMessage(
          isProblemError(error)
            ? `${error.problem.title}：${error.message}`
            : "无法连接本地服务，请确认 Compose 服务已启动。",
        );
        setPhase("unavailable");
        return false;
      } finally {
        if (!controller.signal.aborted) pendingCheck.current = null;
      }
    },
    [applySession, cancelCheck],
  );

  useEffect(() => {
    setProblemListener(
      (problem) => {
        if (problem.status === 401) {
          void load("unauthorized");
        } else if (problem.status === 403 && problem.problem.code === "CSRF_REJECTED") {
          // 刷新令牌，保留页面输入，交由用户决定是否重新提交。
          void load("csrf");
        }
      },
      () => activeGeneration.current,
    );
    void load("connect");
    return () => {
      setProblemListener(null);
      activeGeneration.current += 1;
      cancelCheck();
    };
  }, [cancelCheck, load]);

  const login = useCallback(
    async (password: string) => {
      if (session === null || session.csrf_token.length === 0) {
        throw new Error("预认证会话尚未建立");
      }
      cancelCheck();
      setErrorMessage(null);
      try {
        const next = await loginRequest(password, session.csrf_token);
        cancelCheck();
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
    [applySession, cancelCheck, session],
  );

  const logout = useCallback(async () => {
    const current = session;
    if (current === null || logoutInFlightRef.current) {
      return;
    }
    logoutInFlightRef.current = true;
    cancelCheck();
    setLogoutPending(true);
    setErrorMessage(null);
    try {
      await logoutRequest(current.csrf_token, newIdempotencyKey());
      applySession(null);
    } catch (error) {
      let confirmedLogout = false;
      try {
        const confirmed = await getSession();
        applySession(confirmed);
        confirmedLogout = !confirmed.authenticated;
      } catch {
        // 未确认注销时保留原会话，已收到 401 则必须重新连接。
        if (!authenticatedRef.current) setPhase("unavailable");
      }
      if (!confirmedLogout) {
        setErrorMessage("注销未被服务端确认，当前会话可能仍然有效。请重试或关闭浏览器。");
        throw error;
      }
    } finally {
      logoutInFlightRef.current = false;
      setLogoutPending(false);
    }
  }, [applySession, cancelCheck, session]);

  const reconnect = useCallback(async () => {
    await load("connect");
  }, [load]);

  const recoverAfterStreamInterruption = useCallback(() => load("stream"), [load]);

  const contextValue: SessionContextValue = {
    phase,
    session,
    csrfToken: session?.csrf_token ?? "",
    isCurrentSession,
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
      <SessionLoading
        label={phase === "recovering" ? "正在重新验证会话" : "正在连接本地 FinIntel 服务"}
      />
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
