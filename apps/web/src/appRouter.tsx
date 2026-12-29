import { lazy } from "react";
import { Navigate, Route, Routes, useParams } from "react-router-dom";

import { navigationItems } from "./components/navigation";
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
const NotificationsPage = lazy(() => import("./pages/NotificationsPage"));

function DetailPlaceholder({ module, description }: { module: string; description: string }) {
  const params = useParams();
  const objectId = Object.values(params)[0];
  return (
    <PlaceholderPage
      module={`${module}详情`}
      description={`${description}${objectId === undefined ? "" : ` 编号：${objectId}。`}`}
      detail
    />
  );
}

export function AppRouter() {
  return (
    <Routes>
      <Route element={<AppShell />}>
        {navigationItems.map(({ path, title, plannedDescription }) =>
          plannedDescription === undefined ? null : (
            <Route
              key={path}
              path={path}
              element={<PlaceholderPage module={title} description={plannedDescription} />}
            />
          ),
        )}
        <Route index element={<OverviewPage />} />
        <Route path="live" element={<LivePage />} />
        <Route path="live/:sessionId" element={<LivePage />} />
        <Route
          path="intelligence/:id"
          element={
            <DetailPlaceholder module="情报" description="情报详情、版本与证据面板尚未开放。" />
          }
        />
        <Route
          path="events/:eventId"
          element={
            <DetailPlaceholder module="情报事件" description="跨来源事件聚合与历史版本尚未开放。" />
          }
        />
        <Route
          path="contents/duplicates"
          element={
            <PlaceholderPage
              module="重复审核"
              detail
              description="去重候选、合并影响与解除归并尚未开放。"
            />
          }
        />
        <Route
          path="contents/:contentId"
          element={
            <DetailPlaceholder module="内容" description="内容详情与版本、媒体状态尚未开放。" />
          }
        />
        <Route
          path="research/:conversationId"
          element={
            <DetailPlaceholder module="研究会话" description="研究对话、证据和费用信息尚未开放。" />
          }
        />
        <Route
          path="predictions/:id"
          element={
            <DetailPlaceholder module="预测" description="预测条件、验证方法与证据详情尚未开放。" />
          }
        />
        <Route
          path="reports/:id"
          element={
            <DetailPlaceholder module="报告" description="报告正文、引用与历史版本尚未开放。" />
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
        <Route path="settings" element={<Navigate to="/settings/status" replace />} />
        <Route path="settings/appearance" element={<Navigate to="/settings/providers" replace />} />
        <Route path="settings/live-ai" element={<Navigate to="/settings/providers" replace />} />
        <Route path="settings/budget" element={<Navigate to="/settings/billing" replace />} />
        <Route
          path="settings/backup"
          element={<Navigate to="/settings/storage?tab=backups" replace />}
        />
        <Route path="settings/notifications" element={<Navigate to="/notifications" replace />} />
        <Route path="settings/:section" element={<SettingsPage />} />
        <Route path="notifications" element={<NotificationsPage />} />
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  );
}
