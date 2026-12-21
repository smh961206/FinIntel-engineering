// 独立合成演练入口。正式应用不导入此模块。
import { ShieldCheck } from "lucide-react";
import { StrictMode, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { connect, type Panel } from "../../../scripts/m101_handoff_client";
import { AuthorizationScanView } from "./components/AuthorizationActions";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogDescription,
  DialogTitle,
} from "./components/ui/dialog";
import { pointerHandlers } from "./components/handoffPointer";
import { Spinner } from "./components/ui/skeleton";
import { Button } from "./components/ui/button";
import "./styles.css";

type Input = Exclude<ReturnType<Panel["take"]>, string | null>;
type View = { mode: Parameters<Panel["render"]>[0]; image: string; generation: string };
const waiting: View = { mode: "waiting", image: "", generation: "" };

export function Trial() {
  const [open, setOpen] = useState(true);
  const [view, setView] = useState<View>();
  const [round, setRound] = useState(0);
  const [seconds, setSeconds] = useState(0);
  const [unavailable, setUnavailable] = useState(false);
  const [ended, setEnded] = useState("");
  const deadline = useRef(Infinity);
  const lifetime = useRef<AbortController | null>(null);
  const pending = useRef<Input[]>([]);
  const next = useRef(1);
  const drag = useRef<{ id: number; rect: DOMRect } | null>(null);
  useEffect(() => () => lifetime.current?.abort(), []);
  function stop() {
    lifetime.current?.abort();
    pending.current = [];
    drag.current = null;
    setEnded(Date.now() >= deadline.current ? "演练已过期，未登录" : "演练已结束，未登录");
    setView(undefined);
    document.body.dataset.ended = "true";
  }
  function start() {
    if (lifetime.current || document.hidden) return;
    const controller = new AbortController();
    lifetime.current = controller;
    setView(waiting);
    deadline.current = Date.now() + 90000;
    let last = performance.now();
    const timer = window.setInterval(() => {
      const left = Math.ceil((deadline.current - Date.now()) / 1000);
      if (left <= 0 || performance.now() - last > 2000) stop();
      else setSeconds(left);
    }, 100);
    controller.signal.addEventListener("abort", () => window.clearInterval(timer), { once: true });
    const csrf = document.querySelector<HTMLMetaElement>('meta[name="csrf"]')?.content;
    if (!csrf) return stop();
    void connect(
      csrf,
      {
        stop,
        unavailable() {
          setUnavailable(true);
        },
        deadline(value) {
          deadline.current = Math.min(deadline.current, value);
          setSeconds(Math.ceil((deadline.current - Date.now()) / 1000));
        },
        get ended() {
          return controller.signal.aborted;
        },
        take() {
          last = performance.now();
          return pending.current.shift() ?? null;
        },
        clearPanel() {
          setView(waiting);
        },
        render(mode, image, generation, currentRound) {
          setRound(currentRound);
          if (drag.current || pending.current.length) return stop();
          next.current = 1;
          setView({ mode, image, generation });
        },
      },
      controller.signal,
    ).catch(stop);
  }
  const handlers = () =>
    pointerHandlers({
      generation: view?.generation,
      pending,
      next,
      drag,
      deadline,
      stopped: () => !!lifetime.current?.signal.aborted,
      stop,
      released: () => setView(waiting),
    });
  return (
    <Dialog
      open={open}
      onOpenChange={(value) => {
        if (!value) stop();
        setOpen(value);
      }}
    >
      <DialogContent motion="right-sheet">
        <DialogHeader>
          <DialogTitle icon={ShieldCheck}>抖音授权 · 离线演练</DialogTitle>
          <DialogDescription className="text-sm text-secondary">
            仅使用合成画面，不连接抖音。请勿扫码。
          </DialogDescription>
        </DialogHeader>
        <DialogBody>
          {ended && unavailable ? (
            <>
              <p role="status">演练服务连接中断，未登录</p>
              <p className="text-sm text-secondary">
                操作结果未确认。服务恢复后，请重新打开演练并手动开始。
              </p>
            </>
          ) : ended ? (
            <>
              <p role="status">{ended}</p>
              <p className="text-sm text-secondary">如需重试，请重新启动离线演练。</p>
            </>
          ) : !view ? null : (
            <>
              <AuthorizationScanView seconds={seconds}>
                <p>
                  {view.mode === "manual" ? (
                    round === 2 ? (
                      "请再次在模拟区域内拖动"
                    ) : (
                      "请在模拟区域内拖动"
                    )
                  ) : view.mode === "qr" ? (
                    round === 2 ? (
                      "已更新测试二维码，请勿扫码"
                    ) : (
                      "测试二维码，请勿扫码"
                    )
                  ) : (
                    <span className="inline-flex items-center gap-2">
                      <Spinner />
                      正在核验
                    </span>
                  )}
                </p>
                {view.image && (
                  <img
                    key={view.generation || view.mode}
                    id="frame"
                    data-mode={view.mode}
                    alt={view.mode === "qr" ? "合成二维码" : "模拟验证区域"}
                    src={view.image}
                    className="mx-auto my-5 max-w-full select-none data-[mode=manual]:cursor-grab data-[mode=manual]:touch-none"
                    draggable={false}
                    onError={stop}
                    onPointerDown={(e) => handlers().onPointerDown(e)}
                    onPointerMove={(e) => handlers().onPointerMove(e)}
                    onPointerUp={(e) => handlers().onPointerUp(e)}
                    onPointerCancel={() => handlers().onPointerCancel()}
                    onLostPointerCapture={() => handlers().onLostPointerCapture()}
                  />
                )}
              </AuthorizationScanView>
            </>
          )}
        </DialogBody>
        <DialogFooter>
          {ended && unavailable ? (
            <Button onClick={() => window.location.reload()}>重新打开演练</Button>
          ) : ended ? null : !view ? (
            <Button onClick={start}>开始离线验证</Button>
          ) : (
            <Button id="cancel" onClick={stop}>
              取消演练
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
const root = document.getElementById("root");
if (!root) throw Error("缺少演练挂载节点");
createRoot(root).render(
  <StrictMode>
    <Trial />
  </StrictMode>,
);
