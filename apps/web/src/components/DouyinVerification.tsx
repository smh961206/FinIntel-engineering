import { ShieldCheck } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import { cancelAuth } from "../api/credentials";
import { useSession } from "../session/SessionProvider";
import { ManualArea } from "./ManualArea";
import { Dialog, DialogContent, DialogHeader, DialogBody, DialogTitle } from "./ui/dialog";

const HIDDEN_CLAIM_MS = 2000;

function newLease() {
  return Array.from(crypto.getRandomValues(new Uint8Array(32)), (b) =>
    b.toString(16).padStart(2, "0"),
  ).join("");
}

export function DouyinVerification() {
  const { csrfToken } = useSession();
  const [current, setCurrent] = useState<{ id: string; lease: string }>();
  const done = useCallback(() => setCurrent(undefined), []);
  const stop = useCallback(() => {
    if (current) void cancelAuth(current.id, csrfToken, current.lease).catch(() => {});
    done();
  }, [current, csrfToken, done]);

  useEffect(() => {
    if (current) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number | undefined;
    let pendingId: string | undefined;
    let hiddenSince: number | undefined;
    function claim(id: string) {
      pendingId = undefined;
      hiddenSince = undefined;
      setCurrent({ id, lease: newLease() });
    }
    function onVisible() {
      if (document.visibilityState === "visible" && pendingId) claim(pendingId);
    }
    async function wait() {
      try {
        const { data } = await api.GET("/auth-sessions/verification", {
          signal,
          cache: "no-store",
        });
        if (signal.aborted) return;
        if (data?.handoff_required && data.platform === "douyin" && data.state === "pending") {
          pendingId = data.id;
          if (document.visibilityState === "visible") {
            claim(data.id);
            return;
          }
          hiddenSince ??= Date.now();
          // 可见标签优先领取。若本页持续在后台，仍领取并保留弹窗，避免验证窗口期空过。
          if (Date.now() - hiddenSince >= HIDDEN_CLAIM_MS) {
            claim(data.id);
            return;
          }
        } else {
          pendingId = undefined;
          hiddenSince = undefined;
        }
        timer = window.setTimeout(() => void wait(), 250);
      } catch {
        if (!signal.aborted) timer = window.setTimeout(() => void wait(), 5000);
      }
    }
    document.addEventListener("visibilitychange", onVisible);
    void wait();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [current]);

  if (!current) return null;
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) stop();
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
          <ManualArea
            id={current.id}
            lease={current.lease}
            csrf={csrfToken}
            stop={stop}
            done={done}
          />
        </DialogBody>
      </DialogContent>
    </Dialog>
  );
}
