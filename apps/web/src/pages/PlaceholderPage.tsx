import { DetailPageHeader } from "../components/DetailPageHeader";

import { PageHeader } from "../components/PageHeader";
import { NotFoundState, NotImplementedState } from "../components/states";

export function PlaceholderPage({
  module,
  description,
  backTo,
}: {
  module: string;
  description: string;
  backTo?: string;
}) {
  return (
    <div className="space-y-5">
      {backTo ? <DetailPageHeader backTo={backTo} title={module} /> : <PageHeader />}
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
