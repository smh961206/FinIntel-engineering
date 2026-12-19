import { DetailPageHeader } from "../components/DetailPageHeader";

import { PageHeader } from "../components/PageHeader";
import { NotFoundState, NotImplementedState } from "../components/states";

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
    <div className="space-y-5">
      {detail ? <DetailPageHeader title={module} /> : <PageHeader />}
      <NotImplementedState module={module} description={description} pageHeading={false} />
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
