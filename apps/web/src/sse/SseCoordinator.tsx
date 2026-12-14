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
import { compareDecimalStrings } from "../lib/utils";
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
  const { session, recoverAfterStreamInterruption } = useSession();
  const [control, setControl] = useState<StreamControl | null>(null);
  const [status, setStatus] = useState<SseStatus>("initializing");
  const [lastAppliedEventId, setLastAppliedEventId] = useState("0");
  const [lastEventAt, setLastEventAt] = useState<string | null>(null);
  const [resetReason, setResetReason] = useState<string | null>(null);
  const lastAppliedRef = useRef("0");
  const resetInFlightRef = useRef(false);
  const authenticated = session?.authenticated === true;

  const rebuildFromSnapshot = useCallback(
    async (reason: string | null) => {
      if (resetInFlightRef.current) {
        return;
      }
      resetInFlightRef.current = true;
      setResetReason(reason);
      setStatus("resetting");
      setControl(null);
      try {
        const snapshot = await queryClient.query({
          queryKey: queryKeys.snapshot,
          queryFn: ({ signal }) => getSnapshot(signal),
          staleTime: 0,
        });
        lastAppliedRef.current = snapshot.cursor;
        setLastAppliedEventId(snapshot.cursor);
        await queryClient.invalidateQueries();
        setControl({
          epoch: snapshot.epoch,
          cursor: snapshot.cursor,
        });
      } catch {
        setStatus("unavailable");
      } finally {
        resetInFlightRef.current = false;
      }
    },
    [queryClient],
  );

  useEffect(() => {
    if (!authenticated) {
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
    if (control === null || !authenticated) {
      return;
    }
    const bridge = new QueryEventBridge(queryClient);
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
          if (!authenticated && !disposed) {
            source.close();
            setStatus("session_required");
          }
        });
      }, 600);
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
      source.close();
      void rebuildFromSnapshot(reason);
    };

    const handleTopic = (topic: string, frame: MessageEvent<string>) => {
      const event: DomainEvent | null = parseDomainEvent(frame.data);
      if (event === null || event.topic !== topic) {
        source.close();
        void rebuildFromSnapshot("schema_unsupported");
        return;
      }
      if (event.epoch !== control.epoch) {
        source.close();
        void rebuildFromSnapshot("epoch_changed");
        return;
      }
      if (
        compareDecimalStrings(event.event_id, lastAppliedRef.current) <= 0 ||
        !eventIdIsAfter(event.event_id, lastAppliedRef.current)
      ) {
        return;
      }
      lastAppliedRef.current = event.event_id;
      setLastAppliedEventId(event.event_id);
      setLastEventAt(event.occurred_at);
      bridge.apply(event);
    };

    source.onopen = () => {
      setStatus("connected");
    };
    source.onerror = () => {
      if (!disposed) {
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
      bridge.dispose();
      source.close();
    };
  }, [authenticated, control, queryClient, rebuildFromSnapshot, recoverAfterStreamInterruption]);

  const value: SseCoordinatorValue = {
    status,
    epoch: control?.epoch ?? null,
    lastAppliedEventId,
    lastEventAt,
    resetReason,
  };

  return <SseContext.Provider value={value}>{children}</SseContext.Provider>;
}
