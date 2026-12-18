import { RecordingStopError } from "../api/recordingStop";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { queryKeys } from "../api/queryKeys";
import { getHealth, runtimeMode } from "../api/session";
import { listCredentials } from "../api/credentials";
import { PlatformLogo } from "../components/PlatformLogo";
import { isProblemError } from "../api/client";
import { avatarUrl, type Account, type Creator } from "../api/creators";
import { Button } from "../components/ui/button";
import { Badge } from "../components/ui/badge";
import { platform } from "./creatorConfig";
import { cn } from "../lib/utils";

export function Failure({
  error,
  reload,
  retrying = false,
}: {
  error: unknown;
  reload?: () => void;
  retrying?: boolean;
}) {
  if (!error) return null;
  const message =
    isProblemError(error) || error instanceof RecordingStopError
      ? error.message
      : "暂时无法连接博主服务，请检查连接。";
  return (
    <div role="alert" className="flex items-center gap-3 text-sm text-danger">
      {message}
      {reload ? (
        <Button size="compact" loading={retrying} onClick={reload}>
          重新加载
        </Button>
      ) : null}
    </div>
  );
}

export function Avatar({
  creator,
  accounts,
  large = false,
}: {
  creator: Pick<Creator, "id" | "name" | "active">;
  accounts: Pick<Account, "id" | "creator_id" | "platform">[] | undefined;
  large?: boolean;
}) {
  // 订阅全局状态，避免每个头像发起独立的授权检查。
  const health = useQuery({
    queryKey: queryKeys.health,
    queryFn: ({ signal }) => getHealth(signal),
    enabled: false,
  });
  const credentials = useQuery({
    queryKey: [...queryKeys.credentials, "platform"],
    queryFn: ({ signal }) => listCredentials(signal),
    enabled: false,
  });
  const available =
    creator.active &&
    health.isSuccess &&
    health.data.status === "ok" &&
    runtimeMode(health.data) === "auth" &&
    credentials.isSuccess;
  const ids = available
    ? (["bilibili", "douyin"] as const).flatMap((kind) => {
        const account = accounts?.find((a) => a.platform === kind && a.creator_id === creator.id);
        return account &&
          credentials.data.items.some(
            (c) => c.platform === kind && c.state === "valid" && c.reusable,
          )
          ? [account.id]
          : [];
      })
    : [];
  return (
    <span
      aria-hidden
      className={cn(
        "relative grid shrink-0 place-items-center overflow-hidden rounded-full bg-accent-soft font-semibold text-accent",
        large ? "size-13 text-xl" : "size-9 text-sm",
      )}
    >
      {Array.from(creator.name)[0]}
      {ids.length > 0 && <AvatarImage key={ids.join(":")} ids={ids} />}
    </span>
  );
}

function AvatarImage({ ids }: { ids: string[] }) {
  const [index, setIndex] = useState(0);
  const [loaded, setLoaded] = useState(false);
  const id = ids[index];
  if (!id) return null;
  return (
    <img
      key={id}
      alt=""
      src={avatarUrl(id)}
      loading="lazy"
      decoding="async"
      className={cn("absolute inset-0 size-full bg-surface object-cover", !loaded && "opacity-0")}
      onLoad={() => setLoaded(true)}
      onError={() => {
        setLoaded(false);
        setIndex(index + 1);
      }}
    />
  );
}

export function StateBadge({ active }: { active: boolean }) {
  return (
    <Badge className={cn("shrink-0", active && "border-success/15 bg-success/8 text-success")}>
      <span className="size-1.5 rounded-full bg-current" />
      {active ? "已启用" : "已停用"}
    </Badge>
  );
}

export function PlatformBadge({
  kind,
  compact = true,
}: {
  kind: Account["platform"];
  compact?: boolean;
}) {
  return (
    <span
      role="img"
      aria-label={platform[kind]}
      title={platform[kind]}
      className="relative inline-flex shrink-0"
    >
      <PlatformLogo platform={kind} compact={compact} />
    </span>
  );
}
