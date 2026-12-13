import { Link } from "react-router-dom";

import { NotFoundState, NotImplementedState } from "../components/states";
import { Button } from "../components/ui/button";

export function PlaceholderPage({
  module,
  description,
  detail = false,
}: {
  module: string;
  description: string;
  detail?: boolean;
}) {
  return (
    <div className="space-y-4">
      {detail ? (
        <Button asChild variant="ghost" size="compact">
          <Link to={`/${module === "任务详情" ? "tasks" : ""}`}>返回模块入口</Link>
        </Button>
      ) : null}
      <NotImplementedState module={module} description={description} />
    </div>
  );
}

export function NotFoundPage() {
  return (
    <div className="surface-panel">
      <NotFoundState
        title="页面不存在"
        description="该路由不在已批准的信息架构中，或对象链接已经失效。"
      />
    </div>
  );
}
