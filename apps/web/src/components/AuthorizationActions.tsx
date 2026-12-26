import { Spinner } from "./ui/skeleton";
import { Clock3, ShieldCheck } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, isProblemError } from "../api/client";
import {
  cancelAuth,
  getAuth,
  isTemporaryAuthReadError,
  leaseHeader,
  recheckCredential,
  revokeAuth,
  startAuth,
  type Credential,
  type AuthSession,
} from "../api/credentials";
import { queryKeys } from "../api/queryKeys";
import { useSession } from "../session/SessionProvider";
import { ManualArea } from "./ManualArea";
import { Button } from "./ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogTitle,
} from "./ui/dialog";

type ScanInfo = Pick<AuthSession, "id" | "expires_at" | "platform"> & { lease: string | undefined };

// 仅重试原会话的只读请求。抖音扫码页超过 15 秒未收到心跳会由 Collector 关闭。
const scanRetryDelays = [1000, 2000, 4000];
const scanHeartbeatMs = 15_000;

const scanFailures: Record<NonNullable<AuthSession["failure_code"]>, string> = {
  SCAN_CHALLENGE: "抖音提示需要本人验证，但未能加载可操作的验证区域，扫码已停止。",
  SCAN_FRAME: "抖音登录页出现未确认的子页面，扫码已停止。",
  SCAN_QR_REJECTED: "抖音二维码未通过核验，扫码已停止。请勿使用之前的二维码。",
};

function ScanPanel({
  scan,
  finish,
  cancel,
}: {
  scan: ScanInfo;
  finish: (message: string) => void;
  cancel: () => void;
}) {
  const [image, setImage] = useState<string>();
  const [seconds, setSeconds] = useState(0);
  const [scanned, setScanned] = useState(false);
  const [reconnecting, setReconnecting] = useState(false);
  const { id, expires_at, platform, lease } = scan;
  const { csrfToken } = useSession();
  const [manual, setManual] = useState(false);
  const done = useCallback(() => setManual(false), []);
  const stop = useCallback(
    (reason?: string) => {
      void cancelAuth(id, csrfToken, lease).catch(() => {});
      finish(reason ?? "验证操作中断，请重新扫码。");
    },
    [id, csrfToken, lease, finish],
  );
  useEffect(() => {
    const tick = window.setInterval(
      () => setSeconds(Math.max(0, Math.ceil((Date.parse(expires_at) - Date.now()) / 1000))),
      manual ? 250 : 1000,
    );
    return () => window.clearInterval(tick);
  }, [manual, expires_at]);
  useEffect(() => {
    if (manual) return;
    const controller = new AbortController();
    const signal = controller.signal;
    if (lease) window.addEventListener("pagehide", () => stop(), { signal });
    const stopped = () => signal.aborted;
    let url: string | undefined;
    let timer: number | undefined;
    let stale: number | undefined;
    let failures = 0;
    const expires = Date.parse(expires_at);
    let heartbeat = lease ? Date.now() + scanHeartbeatMs : Infinity;
    function clearImage() {
      window.clearTimeout(stale);
      if (url) URL.revokeObjectURL(url);
      url = undefined;
      setImage(undefined);
    }
    async function check() {
      const remainingMs = expires - Date.now();
      if (remainingMs <= 0) {
        finish("二维码已过期，请重新授权");
        return;
      }
      setSeconds(Math.ceil(remainingMs / 1000));
      let delay = 1000;
      let requestingQr = false;
      const timeout = AbortSignal.timeout(Math.min(4000, remainingMs));
      const readSignal = AbortSignal.any([signal, timeout]);
      try {
        const current = await getAuth(id, readSignal, lease);
        if (signal.aborted) return;
        if (current.id !== id || current.platform !== platform) return stop();
        heartbeat = lease && current.state === "pending" ? Date.now() + scanHeartbeatMs : Infinity;
        if (current.state === "confirmed") {
          finish("授权已确认");
          return;
        }
        if (current.state === "scanned") {
          clearImage();
          setScanned(true);
        } else if (current.state !== "pending") {
          if (
            platform === "douyin" &&
            current.state === "failed" &&
            current.failure_code &&
            Object.hasOwn(scanFailures, current.failure_code)
          ) {
            finish(scanFailures[current.failure_code]);
          } else {
            finish(current.state === "expired" ? "二维码已过期" : "授权已结束，请重新检查");
          }
          return;
        } else if (current.handoff_required) {
          clearImage();
          if (!lease || platform !== "douyin") return stop();
          setManual(true);
          return;
        } else if (!url || platform === "douyin") {
          requestingQr = true;
          const requested = Date.now();
          const { data } = await api.GET("/auth-sessions/{session_id}/qr", {
            params: { path: { session_id: id } },
            signal: readSignal,
            headers: leaseHeader(lease),
            parseAs: "blob",
            cache: "no-store",
          });
          if (stopped()) return;
          clearImage();
          const remaining =
            Math.min(expires, platform === "douyin" ? requested + 2000 : Infinity) - Date.now();
          if (remaining > 0 && data?.type === "image/png") {
            url = URL.createObjectURL(data);
            setImage(url);
            stale = window.setTimeout(clearImage, remaining);
          }
        }
        failures = 0;
        setReconnecting(false);
      } catch (error) {
        if (signal.aborted) return;
        clearImage();
        if (isProblemError(error) && (error.unauthenticated || error.forbidden)) {
          finish("当前页面没有操作权限，请刷新后重试。");
          return;
        }
        if (requestingQr && isProblemError(error) && error.status === 404) {
          // 当前未发布二维码，正常轮询，以便及时发现已扫码或本人验证。
          failures = 0;
          setReconnecting(false);
        } else {
          const temporary = isTemporaryAuthReadError(error, timeout.aborted);
          const backoff = scanRetryDelays[failures++];
          if (!temporary || backoff === undefined) {
            finish("暂时无法读取授权会话，请检查连接");
            return;
          }
          const retryAfter = isProblemError(error) ? (error.retryAfterSeconds ?? 0) * 1000 : 0;
          delay = Math.max(backoff, retryAfter);
          if (Date.now() + delay >= heartbeat) {
            finish("扫码连接中断，请稍后重新检查授权状态");
            return;
          }
          setReconnecting(true);
        }
      }
      if (!stopped())
        timer = window.setTimeout(() => void check(), Math.min(delay, expires - Date.now()));
    }
    void check();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      window.clearTimeout(stale);
      if (url) URL.revokeObjectURL(url);
    };
  }, [id, expires_at, platform, finish, manual, lease, stop]);
  if (manual && lease) {
    return (
      <Dialog
        open
        onOpenChange={(open) => {
          if (!open) cancel();
        }}
      >
        <DialogContent
          variant="verification"
          aria-describedby={undefined}
          onPointerDownOutside={(event) => event.preventDefault()}
        >
          <DialogHeader>
            <DialogTitle icon={ShieldCheck}>抖音安全验证</DialogTitle>
          </DialogHeader>
          <DialogBody className="p-0">
            <ManualArea id={id} lease={lease} csrf={csrfToken} stop={stop} done={done} />
          </DialogBody>
          <DialogFooter className="justify-between">
            <span className="flex items-center gap-1.5 text-sm text-secondary tabular-nums">
              <Clock3 aria-hidden className="size-4" />
              剩余 {seconds} 秒
            </span>
            <DialogClose asChild>
              <Button size="compact">取消扫码</Button>
            </DialogClose>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    );
  }
  return (
    <AuthorizationScanView seconds={seconds}>
      {reconnecting ? (
        <span className="inline-flex items-center gap-2">
          <Spinner className="text-accent" />
          正在重新连接授权会话
        </span>
      ) : scanned ? (
        <span className="inline-flex items-center gap-2">
          <Spinner className="text-accent" />
          已扫码，正在复验
        </span>
      ) : image ? (
        <img className="mx-auto size-40" src={image} alt="平台授权二维码" />
      ) : (
        <span className="mx-auto flex size-40 flex-col items-center justify-center gap-2 rounded-lg bg-surface-muted">
          <Spinner className="size-5 text-accent" />
          正在获取二维码…
        </span>
      )}
    </AuthorizationScanView>
  );
}

export function AuthorizationScanView({
  seconds,
  children,
}: {
  seconds: number;
  children: ReactNode;
}) {
  return (
    <div role="status" className="mt-3 text-center text-xs text-secondary">
      {children}
      <p className="mt-1">剩余 {seconds} 秒</p>
    </div>
  );
}

export function AuthorizationActions({
  credential,
  stale = false,
}: {
  credential: Credential;
  stale?: boolean;
}) {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const [scan, setScan] = useState<ScanInfo>();
  const creating = useRef<string | undefined>(undefined);
  const mounted = useRef(false);
  const active = useRef<ScanInfo | undefined>(undefined);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      const old = active.current;
      if (old?.lease) void cancelAuth(old.id, csrfToken, old.lease).catch(() => {});
    };
  }, [csrfToken]);
  const [message, setMessage] = useState("");
  const [confirm, setConfirm] = useState(false);
  const finish = useCallback(
    (value: string) => {
      active.current = undefined;
      creating.current = undefined;
      setScan(undefined);
      setMessage(value);
      setConfirm(false);
      void client.invalidateQueries({ queryKey: queryKeys.credentials });
      void client.invalidateQueries({ queryKey: queryKeys.liveMonitors });
    },
    [client],
  );
  const action = useMutation({
    retry: false,
    mutationFn: async (kind: "check" | "scan" | "reauthorize" | "revoke" | "cancel") => {
      if (kind === "cancel" && scan) {
        active.current = undefined;
        setScan(undefined);
        await cancelAuth(scan.id, csrfToken, scan.lease);
        return "已取消";
      }
      if (kind === "revoke") {
        await revokeAuth(credential.platform, csrfToken);
        return "已撤销本地授权";
      }
      if (kind === "check") return recheckCredential(credential.platform, csrfToken);
      creating.current =
        credential.platform === "douyin"
          ? Array.from(crypto.getRandomValues(new Uint8Array(32)), (b) =>
              b.toString(16).padStart(2, "0"),
            ).join("")
          : undefined;
      return startAuth(credential.platform, csrfToken, kind === "reauthorize", creating.current);
    },
    onSuccess: (result) => {
      if (typeof result === "string") {
        finish(result);
        return;
      }
      if ("id" in result) {
        setMessage("");
        const pending = { ...result, lease: creating.current };
        creating.current = undefined;
        if (!mounted.current) {
          if (pending.lease) void cancelAuth(result.id, csrfToken, pending.lease).catch(() => {});
          return;
        }
        active.current = pending;
        setScan(pending);
      } else
        finish(
          result.reusable
            ? "连接已确认"
            : result.requires_scan
              ? "需要重新扫码授权"
              : "登录状态待确认，已保留原凭证",
        );
    },
    onError: (error, kind) => {
      if (isProblemError(error)) {
        if (
          credential.platform === "douyin" &&
          (kind === "scan" || kind === "reauthorize") &&
          error.status === 409
        )
          return finish("扫码请求冲突。请回到原页面继续，若已关闭，请等 15 秒再试。");
        if (error.status === 401 || error.status === 403)
          return finish("当前页面没有操作权限，请刷新后重试。");
        if (error.status === 503) return finish("授权服务暂不可用，请稍后重试。");
      }
      finish("操作未确认，请检查连接后重试");
    },
  });
  if (stale && !scan) return null;
  return (
    <>
      {scan ? (
        <ScanPanel
          key={scan.id}
          scan={scan}
          finish={finish}
          cancel={() => action.mutate("cancel")}
        />
      ) : null}
      {message && !stale ? (
        <p role="status" className="mt-2 text-xs text-secondary">
          {message}
        </p>
      ) : null}
      <fieldset disabled={action.isPending} className="mt-3 flex min-w-0 flex-wrap gap-2">
        {scan || (action.isPending && action.variables === "cancel") ? (
          <Button
            size="compact"
            loading={action.isPending && action.variables === "cancel"}
            loadingLabel="取消中"
            onClick={() => action.mutate("cancel")}
          >
            取消扫码
          </Button>
        ) : confirm ? (
          <>
            <Button
              size="compact"
              loading={action.isPending && action.variables === "revoke"}
              loadingLabel="撤销中"
              onClick={() => action.mutate("revoke")}
            >
              确认撤销本地授权
            </Button>
            <Button size="compact" onClick={() => setConfirm(false)}>
              返回
            </Button>
          </>
        ) : (
          <>
            <Button
              size="compact"
              loading={
                action.isPending && (action.variables === "check" || action.variables === "scan")
              }
              loadingLabel={action.variables === "check" ? "检查中" : "请求中"}
              disabled={!credential.requires_scan && credential.check_phase === "checking"}
              onClick={() => action.mutate(credential.requires_scan ? "scan" : "check")}
            >
              {credential.requires_scan
                ? "扫码授权"
                : credential.state === "unknown"
                  ? "重新检查连接"
                  : "检查连接"}
            </Button>
            {credential.reusable ? (
              <>
                <Button
                  size="compact"
                  loading={action.isPending && action.variables === "reauthorize"}
                  loadingLabel="请求中"
                  onClick={() => action.mutate("reauthorize")}
                >
                  重新授权
                </Button>
                <Button size="compact" onClick={() => setConfirm(true)}>
                  撤销
                </Button>
              </>
            ) : null}
          </>
        )}
      </fieldset>
    </>
  );
}
