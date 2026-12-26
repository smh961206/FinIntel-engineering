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

import { queryKeys } from "../api/queryKeys";
import { getSnapshot, type Snapshot } from "../api/session";
import { useSession } from "../session/SessionProvider";
import { domainEventTopics, parseDomainEvent, type DomainEvent } from "./events";
import { QueryEventBridge, eventIdIsAfter } from "./queryBridge";

export type SseStatus =
  | "initializing"
  | "connecting"
  | "connected"
  | "reconnecting"
  | "resetting"
  | "session_required"
  | "unavailable";

interface SseCoordinatorValue {
  status: SseStatus;
  epoch: string | null;
  lastAppliedEventId: string;
  lastEventAt: string | null;
  resetReason: string | null;
}

interface StreamControl {
  epoch: string;
  cursor: string;
}

const SseContext = createContext<SseCoordinatorValue>({
  status: "initializing",
  epoch: null,
  lastAppliedEventId: "0",
  lastEventAt: null,
  resetReason: null,
});

export function useSseCoordinator(): SseCoordinatorValue {
  return useContext(SseContext);
}

export function SseCoordinator({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [bridge] = useState(() => new QueryEventBridge(queryClient));
  const { session, recoverAfterStreamInterruption } = useSession();
  const [control, setControl] = useState<StreamControl | null>(null);
  const [status, setStatus] = useState<SseStatus>("initializing");
  const [lastAppliedEventId, setLastAppliedEventId] = useState("0");
  const [lastEventAt, setLastEventAt] = useState<string | null>(null);
  const [resetReason, setResetReason] = useState<string | null>(null);
  const lastAppliedRef = useRef("0");
  const resetInFlightRef = useRef<symbol | null>(null);
  const refreshOnReconnect = useRef(false);
  const authenticated = session?.authenticated === true;

  // 连接重建不应丢失隐藏标签页尚未补读的事件。退出登录时丢弃旧会话。
  useEffect(() => {
    if (!authenticated) return;
    const resume = () => {
      if (document.visibilityState === "visible") bridge.flushNow();
    };
    document.addEventListener("visibilitychange", resume);
    return () => {
      document.removeEventListener("visibilitychange", resume);
      bridge.dispose();
    };
  }, [authenticated, bridge]);

  const rebuildFromSnapshot = useCallback(
    async (reason: string | null) => {
      if (resetInFlightRef.current) {
        return;
      }
      const token = Symbol();
      resetInFlightRef.current = token;
      setResetReason(reason);
      setStatus("resetting");
      setControl(null);
      try {
        const snapshot = await queryClient.query({
          queryKey: queryKeys.snapshot,
          queryFn: ({ signal }) => getSnapshot(signal),
          staleTime: 0,
        });
        if (resetInFlightRef.current !== token) return;
        lastAppliedRef.current = snapshot.cursor;
        setLastAppliedEventId(snapshot.cursor);
        await queryClient.invalidateQueries();
        if (resetInFlightRef.current !== token) return;
        setControl({
          epoch: snapshot.epoch,
          cursor: snapshot.cursor,
        });
      } catch {
        if (resetInFlightRef.current === token) setStatus("unavailable");
      } finally {
        if (resetInFlightRef.current === token) resetInFlightRef.current = null;
      }
    },
    [queryClient],
  );

  useEffect(() => {
    if (!authenticated) {
      resetInFlightRef.current = null;
      refreshOnReconnect.current = false;
      setControl(null);
      setStatus("session_required");
      return;
    }
    let active = true;
    setStatus("initializing");
    void queryClient
      .query({
        queryKey: queryKeys.snapshot,
        queryFn: ({ signal }) => getSnapshot(signal),
        staleTime: 0,
      })
      .then((snapshot: Snapshot) => {
        if (!active) {
          return;
        }
        lastAppliedRef.current = snapshot.cursor;
        setLastAppliedEventId(snapshot.cursor);
        setControl({
          epoch: snapshot.epoch,
          cursor: snapshot.cursor,
        });
      })
      .catch(() => {
        if (active) {
          setStatus("unavailable");
        }
      });
    return () => {
      active = false;
    };
  }, [authenticated, queryClient]);

  useEffect(() => {
    if (!authenticated || status !== "unavailable") return;
    const timer = setTimeout(() => void rebuildFromSnapshot(resetReason), 3000);
    return () => clearTimeout(timer);
  }, [authenticated, status, rebuildFromSnapshot, resetReason]);

  useEffect(() => {
    if (control === null || !authenticated) {
      return;
    }
    const source = new EventSource(
      `/api/v1/stream?epoch=${encodeURIComponent(control.epoch)}&after=${encodeURIComponent(control.cursor)}`,
      { withCredentials: true },
    );
    let sessionCheckTimer: ReturnType<typeof setTimeout> | null = null;
    let disposed = false;
    setStatus("connecting");

    const checkSessionAfterDrop = () => {
      if (sessionCheckTimer !== null) {
        return;
      }
      sessionCheckTimer = setTimeout(() => {
        sessionCheckTimer = null;
        void recoverAfterStreamInterruption().then((authenticated) => {
          if (disposed) return;
          if (!authenticated) {
            source.close();
            setStatus("session_required");
          } else if (source.readyState === EventSource.CLOSED) {
            disposed = true;
            bridge.flushNow();
            setControl({ epoch: control.epoch, cursor: lastAppliedRef.current });
          }
        });
      }, 600);
    };

    const reset = (reason: string) => {
      if (disposed) return;
      disposed = true;
      source.close();
      void rebuildFromSnapshot(reason);
    };

    const handleReset = (frame: MessageEvent<string>) => {
      let reason = "unknown";
      try {
        const payload: unknown = JSON.parse(frame.data);
        if (
          typeof payload === "object" &&
          payload !== null &&
          "reason" in payload &&
          typeof payload.reason === "string"
        ) {
          reason = payload.reason;
        }
      } catch {
        reason = "invalid_reset_frame";
      }
      reset(reason);
    };

    const handleTopic = (topic: string, frame: MessageEvent<string>) => {
      if (disposed) return;
      const event: DomainEvent | null = parseDomainEvent(frame.data);
      if (event === null || event.topic !== topic) return reset("schema_unsupported");
      if (event.epoch !== control.epoch) return reset("epoch_changed");
      if (frame.lastEventId !== event.event_id) return reset("event_id_mismatch");
      if (!eventIdIsAfter(event.event_id, lastAppliedRef.current)) return;
      if (BigInt(event.event_id) !== BigInt(lastAppliedRef.current) + 1n) return reset("event_gap");
      try {
        bridge.apply(event);
      } catch {
        return reset("event_apply_failed");
      }
      lastAppliedRef.current = event.event_id;
      setLastAppliedEventId(event.event_id);
      setLastEventAt(event.occurred_at);
    };

    source.onopen = () => {
      if (disposed) return;
      if (sessionCheckTimer !== null) clearTimeout(sessionCheckTimer);
      sessionCheckTimer = null;
      setStatus("connected");
      if (refreshOnReconnect.current) {
        refreshOnReconnect.current = false;
        // 断线期间可能已有其他标签页操作通知。重读权威状态，避免只依赖事件回放。
        void queryClient.invalidateQueries({ queryKey: queryKeys.notifications });
        void queryClient.invalidateQueries({ queryKey: queryKeys.snapshot });
      }
    };
    source.onerror = () => {
      if (!disposed) {
        refreshOnReconnect.current = true;
        setStatus("reconnecting");
        checkSessionAfterDrop();
      }
    };
    source.addEventListener("stream.reset", handleReset as EventListener);
    for (const topic of domainEventTopics) {
      source.addEventListener(topic, ((frame: MessageEvent<string>) => {
        handleTopic(topic, frame);
      }) as EventListener);
    }

    return () => {
      disposed = true;
      if (sessionCheckTimer !== null) {
        clearTimeout(sessionCheckTimer);
      }
      source.close();
    };
  }, [
    authenticated,
    bridge,
    control,
    queryClient,
    rebuildFromSnapshot,
    recoverAfterStreamInterruption,
  ]);

  const value: SseCoordinatorValue = {
    status,
    epoch: control?.epoch ?? null,
    lastAppliedEventId,
    lastEventAt,
    resetReason,
  };

  return <SseContext.Provider value={value}>{children}</SseContext.Provider>;
}
