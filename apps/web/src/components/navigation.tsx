import {
  Bell,
  BookOpen,
  BookOpenText,
  Bot,
  BriefcaseBusiness,
  ChartNoAxesCombined,
  CircleGauge,
  FileText,
  FolderKanban,
  ListChecks,
  Radio,
  Settings,
  Sparkles,
  UsersRound,
  type LucideIcon,
} from "lucide-react";

export const navigationGroups = [
  "工作台",
  "采集管理",
  "财经情报",
  "研究分析",
  "工程管理",
  "系统管理",
] as const;
export type NavigationGroup = (typeof navigationGroups)[number];

export interface NavigationItem {
  path: string;
  title: string;
  description: string;
  plannedDescription?: string;
  keywords?: string;
  icon: LucideIcon;
  group: NavigationGroup;
}

export const navigationItems: NavigationItem[] = [
  {
    path: "/",
    title: "总览",
    description: "查看在播场次、近期记录、任务和费用",
    icon: CircleGauge,
    group: "工作台",
  },
  {
    path: "/notifications",
    title: "通知中心",
    icon: Bell,
    description: "查看业务异常与恢复记录。标记已读不会解除异常。",
    group: "工作台",
  },
  {
    path: "/creators",
    title: "博主管理",
    description: "账号绑定与监控配置",
    icon: UsersRound,
    group: "采集管理",
  },
  {
    path: "/live",
    title: "直播中心",
    keywords: "实时直播",
    description: "查看直播、回放和逐字稿",
    icon: Radio,
    group: "采集管理",
  },
  {
    path: "/contents",
    plannedDescription: "作品列表尚未开放。查看已录制的直播和逐字稿，请前往「直播中心」。",
    title: "内容中心",
    description: "按来源查找作品、发布记录和逐字稿",
    icon: FolderKanban,
    group: "采集管理",
  },
  {
    path: "/intelligence",
    plannedDescription: "事件汇总、证据对照和事实核验尚未开放。",
    title: "情报中心",
    description: "事件、观点与证据核验",
    icon: Sparkles,
    group: "财经情报",
  },
  {
    path: "/views",
    plannedDescription: "博主观点历史、预测条件和到期验证尚未开放。",
    title: "观点追踪",
    description: "观点历史与预测验证",
    icon: ChartNoAxesCombined,
    group: "财经情报",
  },
  {
    path: "/research",
    plannedDescription: "研究会话和研究结果尚未开放。",
    title: "AI 研究助手",
    description: "知识库、联网与深度研究",
    icon: Bot,
    group: "研究分析",
  },
  {
    path: "/knowledge",
    plannedDescription: "跨博主检索原文和出处尚未开放。可在全局搜索中查找页面、博主、直播和任务。",
    title: "知识库",
    description: "查找不同博主的原话和出处",
    icon: BookOpen,
    group: "研究分析",
  },
  {
    path: "/reports",
    plannedDescription:
      "日报、周报和专题报告尚未开放。查看已生成的整场总结，请前往对应的直播详情。",
    title: "报告中心",
    description: "日报、周报与专题报告",
    icon: FileText,
    group: "研究分析",
  },
  {
    path: "/tasks",
    title: "任务中心",
    description: "查看处理进度、结果和失败原因",
    icon: ListChecks,
    group: "工程管理",
  },
  {
    path: "/prompts",
    title: "提示词工程",
    description: "AI 模板、审阅草稿、版本与编译预览",
    icon: BriefcaseBusiness,
    group: "工程管理",
  },
  {
    path: "/glossary",
    title: "词库工程",
    keywords: "财经词库",
    description: "全局与博主专用词库、校对映射和版本发布",
    icon: BookOpenText,
    group: "工程管理",
  },
  {
    path: "/settings",
    title: "系统设置",
    description: "管理接入、运行、费用与数据安全",
    icon: Settings,
    group: "系统管理",
  },
];

const availableItems = navigationItems.filter((item) => !item.plannedDescription);

export function visibleNavigation(showPlanned: boolean) {
  return showPlanned ? navigationItems : availableItems;
}

export function navigationAvailable(path: string): boolean {
  return navigationItems.find((item) => item.path === path)?.plannedDescription === undefined;
}

export function navigationItemForPath(pathname: string): NavigationItem {
  const direct = navigationItems.find((item) => item.path === pathname);
  if (direct !== undefined) {
    return direct;
  }
  const parent = navigationItems
    .filter((item) => item.path !== "/")
    .find((item) => pathname.startsWith(`${item.path}/`));
  return (
    parent ?? {
      path: pathname,
      title: "页面不存在",
      description: "资源不存在或链接已过期",
      icon: FileText,
      group: "工作台",
    }
  );
}

const detailTitles: Record<string, string> = {
  "/creators": "博主详情",
  "/tasks": "任务详情",
  "/live": "直播详情",
};

export function navigationLabelForPath(pathname: string): string {
  pathname = pathname.split(/[?#]/, 1)[0] ?? pathname;
  const item = navigationItemForPath(pathname);
  if (pathname === item.path || item.path === "/settings") {
    return item.title;
  }
  const suffix = pathname.slice(item.path.length + 1).split("/")[0] ?? "";
  if (item.path === "/glossary" && suffix) return item.title + " · 专用词库";
  const shortId = suffix.length > 8 ? `${suffix.slice(0, 8)}…` : suffix;
  const title = detailTitles[item.path] ?? item.title;
  return shortId.length > 0 ? `${title} · ${shortId}` : item.title;
}
