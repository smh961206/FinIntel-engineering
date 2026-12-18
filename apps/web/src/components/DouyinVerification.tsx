import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import { cancelAuth } from "../api/credentials";
import { useSession } from "../session/SessionProvider";
import { ManualArea } from "./ManualArea";
import { Dialog, DialogContent, DialogTitle } from "./ui/dialog";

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
    async function wait() {
      try {
        const { data } = await api.GET("/auth-sessions/verification", {
          signal,
          cache: "no-store",
        });
        if (signal.aborted) return;
        if (data?.handoff_required && data.platform === "douyin" && data.state === "pending") {
          if (document.visibilityState === "visible") {
            const lease = Array.from(crypto.getRandomValues(new Uint8Array(32)), (b) =>
              b.toString(16).padStart(2, "0"),
            ).join("");
            setCurrent({ id: data.id, lease });
            return;
          }
        }
        timer = window.setTimeout(() => void wait(), data ? 1500 : 250);
      } catch {
        if (!signal.aborted) timer = window.setTimeout(() => void wait(), 5000);
      }
    }
    void wait();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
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
        className="app-scrollbar top-1/2 max-h-[calc(100dvh-24px)] w-[min(464px,calc(100vw-24px))] -translate-y-1/2 overflow-y-auto p-0"
        aria-describedby={undefined}
        onPointerDownOutside={(event) => event.preventDefault()}
      >
        <DialogTitle className="border-b border-border px-5 py-4 pr-12">抖音安全验证</DialogTitle>
        <ManualArea
          id={current.id}
          lease={current.lease}
          csrf={csrfToken}
          stop={stop}
          done={done}
        />
      </DialogContent>
    </Dialog>
  );
}
