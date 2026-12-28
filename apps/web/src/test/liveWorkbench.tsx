import { render as rtlRender } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { ReactElement } from "react";
import type { ApiSchemas } from "../api/client";

export function render(ui: ReactElement) {
  const view = rtlRender(<MemoryRouter>{ui}</MemoryRouter>);
  return {
    ...view,
    rerender: (next: ReactElement) => view.rerender(<MemoryRouter>{next}</MemoryRouter>),
  };
}

export const session: ApiSchemas["LiveSession"] = {
  id: "session",
  creator_id: "creator",
  content_id: "content",
  platform: "bilibili",
  // 本地窗口仍可跟随，但监控未确认在播。
  platform_state: "UNKNOWN",
  session_state: "ACTIVE",
  recording_state: "RECORDING",
  ai_state: "RUNNING",
  started_at: null,
  ended_at: null,
  recorded_ms: 123456,
  lag_ms: null,
  revision: 1,
  detected_at: "2026-12-17T00:00:00Z",
};
export const first: ApiSchemas["TranscriptSegment"] = {
  id: "a",
  part_no: 1,
  sequence_no: 0,
  start_ms: 1100,
  end_ms: 31250,
  precision: "SEGMENT",
  raw_version_id: "raw",
  corrected_version_id: "corrected",
  anchor_id: "anchor",
  text: "目标 A+B",
};
export const last = {
  ...first,
  id: "b",
  sequence_no: 2,
  start_ms: 61500,
  end_ms: 88750,
  anchor_id: "next",
  text: "回顾",
};
export const timeline: ApiSchemas["Timeline"] = {
  version_id: "v1",
  content_id: "content",
  entries: [
    {
      entry_key: "topic",
      position: 0,
      heading: "板块观察",
      summary: "市场表现",
      state: "OPEN",
      part_no: 1,
      start_ms: null,
      end_ms: null,
      anchor_ids: ["anchor"],
    },
  ],
  missing_ranges: [{ start_ms: 31250, end_ms: 61500, reason: "转写缺失" }],
};
export function livePlayback(run_id: string, end_ms = 80_000): ApiSchemas["LivePlayback"] {
  return {
    session_id: session.id,
    items: [],
    live: { run_id, start_ms: 0, end_ms },
  };
}
