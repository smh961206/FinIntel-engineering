import { lazy } from "react";
import { Navigate, Route, Routes, useParams } from "react-router-dom";

import { AppShell } from "./components/AppShell";
import { NotFoundPage, PlaceholderPage } from "./pages/PlaceholderPage";

const OverviewPage = lazy(() =>
  import("./pages/OverviewPage").then((module) => ({ default: module.OverviewPage })),
);
const LivePage = lazy(() =>
  import("./pages/LivePage").then((module) => ({ default: module.LivePage })),
);
const CreatorsPage = lazy(() =>
  import("./pages/CreatorsPage").then((module) => ({ default: module.CreatorsPage })),
);
const TasksPage = lazy(() =>
  import("./pages/TasksPage").then((module) => ({ default: module.TasksPage })),
);
const GlossaryPage = lazy(() =>
  import("./pages/GlossaryPage").then((module) => ({ default: module.GlossaryPage })),
);
const PromptsPage = lazy(() =>
  import("./pages/PromptsPage").then((module) => ({ default: module.PromptsPage })),
);
const SettingsPage = lazy(() =>
  import("./pages/SettingsPage").then((module) => ({ default: module.SettingsPage })),
);

function DetailPlaceholder({ module, description }: { module: string; description: string }) {
  const params = useParams();
  const objectId = Object.values(params)[0];
  return (
    <PlaceholderPage
      module={`${module}详情`}
      description={`${description}${objectId === undefined ? "" : ` 请求对象：${objectId}。`}该页面不会无限加载或伪造详情。`}
      detail
    />
  );
}

export function AppRouter() {
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route index element={<OverviewPage />} />
        <Route path="live" element={<LivePage />} />
        <Route path="live/:sessionId" element={<LivePage />} />
        <Route
          path="intelligence"
          element={
            <PlaceholderPage
              module="情报中心"
              description="事件、情报、证据与核验 API 尚未接入，当前不展示模拟情报。"
            />
          }
        />
        <Route
          path="intelligence/:id"
          element={
            <DetailPlaceholder module="情报" description="情报详情、版本与证据面板尚未接入。" />
          }
        />
        <Route
          path="events/:eventId"
          element={
            <DetailPlaceholder module="情报事件" description="跨来源事件聚合与历史版本尚未接入。" />
          }
        />
        <Route
          path="contents"
          element={
            <PlaceholderPage
              module="内容中心"
              description="作品、发布记录、媒体与逐字稿属于 M1，当前不展示虚构内容。"
            />
          }
        />
        <Route
          path="contents/duplicates"
          element={
            <PlaceholderPage
              module="重复审核"
              detail
              description="去重候选、合并影响与解除归并尚未接入。"
            />
          }
        />
        <Route
          path="contents/:contentId"
          element={
            <DetailPlaceholder module="内容" description="内容详情与版本、媒体状态尚未接入。" />
          }
        />
        <Route
          path="research"
          element={
            <PlaceholderPage
              module="AI 研究助手"
              description="研究会话、工具调用、预算等待与正式结果版本尚未接入；SSE 草稿不会被展示为正式知识。"
            />
          }
        />
        <Route
          path="research/:conversationId"
          element={
            <DetailPlaceholder module="研究会话" description="研究对话、证据和费用信息尚未接入。" />
          }
        />
        <Route
          path="knowledge"
          element={
            <PlaceholderPage
              module="知识库"
              description="关键词、语义、实体和时间检索属于 M2，全局搜索当前只支持导航。"
            />
          }
        />
        <Route
          path="views"
          element={
            <PlaceholderPage
              module="观点追踪"
              description="观点、预测与到期验证属于 M2/M3，当前 API 尚未接入。"
            />
          }
        />
        <Route
          path="predictions/:id"
          element={
            <DetailPlaceholder module="预测" description="预测条件、验证方法与证据详情尚未接入。" />
          }
        />
        <Route
          path="reports"
          element={
            <PlaceholderPage
              module="报告中心"
              description="日报、周报、专题报告及版本比较属于 M2/M3，当前不展示模拟报告。"
            />
          }
        />
        <Route
          path="reports/:id"
          element={
            <DetailPlaceholder
              module="报告"
              description="安全 Markdown、引用与报告版本尚未接入。"
            />
          }
        />
        <Route path="creators" element={<CreatorsPage />} />
        <Route path="creators/:id" element={<CreatorsPage />} />
        <Route path="tasks" element={<TasksPage />} />
        <Route path="tasks/:taskId" element={<TasksPage />} />
        <Route path="prompts" element={<PromptsPage />} />
        <Route path="prompts/:templateId" element={<PromptsPage />} />
        <Route path="glossary" element={<GlossaryPage />} />
        <Route path="glossary/:creatorId" element={<GlossaryPage />} />
        <Route path="settings" element={<Navigate to="/settings/providers" replace />} />
        <Route path="settings/appearance" element={<Navigate to="/settings/providers" replace />} />
        <Route path="settings/live-ai" element={<Navigate to="/settings/providers" replace />} />
        <Route path="settings/budget" element={<Navigate to="/settings/providers" replace />} />
        <Route path="settings/:section" element={<SettingsPage />} />
        <Route
          path="notifications"
          element={
            <PlaceholderPage module="通知中心" description="持久通知列表和已读操作尚未接入。" />
          }
        />
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  );
}
