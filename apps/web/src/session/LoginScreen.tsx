import { LockKeyhole, RefreshCw, ServerOff, ShieldCheck } from "lucide-react";
import { useState, type SyntheticEvent } from "react";

import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import type { SessionPhase } from "./SessionProvider";

export function LoginScreen({
  mode,
  errorMessage,
  onLogin,
  onReconnect,
}: {
  mode: Exclude<SessionPhase, "authenticated" | "loading" | "recovering">;
  errorMessage: string | null;
  onLogin: (password: string) => Promise<void>;
  onReconnect: () => Promise<void>;
}) {
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);

  async function submit(event: SyntheticEvent<HTMLFormElement>) {
    event.preventDefault();
    if (password.trim().length === 0 || submitting) {
      return;
    }
    setSubmitting(true);
    try {
      await onLogin(password);
      setPassword("");
    } catch {
      // The provider surfaces a user-readable authentication state.
    } finally {
      setSubmitting(false);
    }
  }

  async function reconnect() {
    setSubmitting(true);
    try {
      await onReconnect();
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <main className="grid min-h-screen place-items-center bg-canvas p-6">
      <section className="surface-panel w-full max-w-md overflow-hidden">
        <div className="border-b border-border bg-sidebar px-6 py-5">
          <div className="flex items-center gap-3">
            <div className="grid size-9 place-items-center rounded-[8px] bg-accent text-sm font-semibold text-accent-foreground">
              FI
            </div>
            <div>
              <h1 className="text-xl leading-[1.3] font-semibold text-ink">FinIntel</h1>
              <p className="text-xs text-secondary">本地财经情报研究终端</p>
            </div>
          </div>
        </div>
        <div className="space-y-5 p-6">
          {mode === "password_required" ? (
            <>
              <div className="flex items-start gap-3">
                <LockKeyhole aria-hidden="true" className="mt-0.5 size-5 text-accent" />
                <div>
                  <h2 className="font-semibold text-ink">需要本地密码</h2>
                  <p className="mt-1 text-sm text-secondary">
                    密码仅用于当前本地服务认证，不会写入浏览器存储。
                  </p>
                </div>
              </div>
              <form className="space-y-3" onSubmit={(event) => void submit(event)}>
                <label className="block text-sm font-medium text-ink" htmlFor="local-password">
                  本地密码
                </label>
                <Input
                  id="local-password"
                  aria-invalid={errorMessage !== null}
                  aria-describedby={errorMessage !== null ? "login-problem" : undefined}
                  type="password"
                  autoComplete="current-password"
                  autoFocus
                  value={password}
                  disabled={submitting}
                  onChange={(event) => setPassword(event.target.value)}
                  placeholder="输入设置时创建的密码"
                />
                {errorMessage !== null ? (
                  <p id="login-problem" role="alert" className="text-sm text-danger">
                    {errorMessage}
                  </p>
                ) : null}
                <Button
                  type="submit"
                  variant="primary"
                  className="w-full"
                  disabled={!password.trim()}
                  loading={submitting}
                  loadingLabel="认证中"
                >
                  进入 FinIntel
                </Button>
              </form>
            </>
          ) : null}

          {mode === "logged_out" ? (
            <>
              <div className="flex items-start gap-3">
                <ShieldCheck aria-hidden="true" className="mt-0.5 size-5 text-success" />
                <div>
                  <h2 className="font-semibold text-ink">已安全注销</h2>
                  <p className="mt-1 text-sm text-secondary">
                    已关闭实时连接并清除页面缓存。重新连接后可继续使用。
                  </p>
                </div>
              </div>
              <Button
                variant="primary"
                className="w-full"
                loading={submitting}
                loadingLabel="连接中"
                onClick={() => void reconnect()}
              >
                <RefreshCw aria-hidden="true" />
                重新连接
              </Button>
            </>
          ) : null}

          {mode === "unavailable" ? (
            <>
              <div className="flex items-start gap-3">
                <ServerOff aria-hidden="true" className="mt-0.5 size-5 text-danger" />
                <div>
                  <h2 className="font-semibold text-ink">本地服务不可用</h2>
                  <p className="mt-1 text-sm text-secondary">
                    {errorMessage ?? "无法连接本地服务，请确认服务已启动后重试。"}
                  </p>
                </div>
              </div>
              <Button
                variant="primary"
                className="w-full"
                loading={submitting}
                loadingLabel="连接中"
                onClick={() => void reconnect()}
              >
                <RefreshCw aria-hidden="true" />
                重试连接
              </Button>
            </>
          ) : null}
        </div>
      </section>
    </main>
  );
}
