import type { ApiSchemas } from "../../api/client";
import { formatBeijingTime } from "../../lib/utils";
import { platform } from "../creatorConfig";

export function liveTitle(session: Pick<ApiSchemas["LiveSession"], "title">) {
  return session.title || "直播标题未获取";
}

export function liveSourceName(source: Pick<ApiSchemas["LiveSession"], "platform_nickname">) {
  return source.platform_nickname || "平台昵称未获取";
}

export function liveTabTitle(session: ApiSchemas["LiveSession"]) {
  const time = formatBeijingTime(session.started_at ?? session.detected_at).slice(0, -3);
  const creator = session.platform_nickname || session.creator_name || "直播";
  const platformName = platform[session.platform];
  const text = `${session.platform_nickname || session.creator_name || platformName} ${time.slice(5)}`;
  const label = [
    `直播详情 · ${session.title || `${platformName} ${time.slice(5)}`}`,
    creator,
    session.title ? platformName : undefined,
    time,
    `#${session.id.slice(0, 8)}`,
  ]
    .filter(Boolean)
    .join(" · ");
  return { text, label };
}
