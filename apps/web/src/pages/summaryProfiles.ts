import { BookOpen, FileText, GitMerge, LayoutList, type LucideIcon } from "lucide-react";
import type { ApiSchemas } from "../api/client";

export type Profile = keyof ApiSchemas["SummaryProfiles"];

export const summaryProfiles = [
  ["chapter_page", "分章分页", FileText, "按原文分页整理分章，完整保留每个锚点"],
  ["chapter_merge", "中间归并", GitMerge, "摘要过多时合并层级，供概览使用"],
  ["overview", "概览", LayoutList, "一次生成综述与补充，分别展示"],
  ["detail", "详述", BookOpen, "按主题展开，保留完整原文依据"],
] as const satisfies readonly [Profile, string, LucideIcon, string][];
