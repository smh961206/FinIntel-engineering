import { BookOpen, FileText, GitMerge, LayoutList, type LucideIcon } from "lucide-react";
import type { ApiSchemas } from "../api/client";

export type Profile = keyof ApiSchemas["SummaryProfiles"];

export const profileLabels = {
  chapter_page: "分章分页",
  chapter_merge: "中间归并",
  overview: "概览",
  detail: "详述",
} as const satisfies Record<Profile, string>;

export const defaultEdition = profileLabels.overview;
export const chapterPhaseNames = [profileLabels.chapter_page, profileLabels.chapter_merge].join(
  "和",
);
export const legacyEditions: readonly string[] = ["综述", "补充"];
export const manualEditions: readonly string[] = [profileLabels.overview, profileLabels.detail];

export function replayLabel(phase: string) {
  return legacyEditions.includes(phase) ? phase + "（旧版）" : phase;
}

export const summaryProfiles = [
  ["chapter_page", profileLabels.chapter_page, FileText, "按原文分页整理分章，完整保留每个锚点"],
  ["chapter_merge", profileLabels.chapter_merge, GitMerge, "摘要过多时合并层级，供概览使用"],
  ["overview", profileLabels.overview, LayoutList, "一次生成综述与补充，分别展示"],
  ["detail", profileLabels.detail, BookOpen, "按主题展开，保留完整原文依据"],
] as const satisfies readonly [Profile, string, LucideIcon, string][];
