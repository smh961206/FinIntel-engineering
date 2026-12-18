import { ArrowLeft, FileSearch, UserRoundSearch } from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";
import { useLayoutStore } from "../stores/layoutStore";
import { navigationItemForPath } from "./navigation";
import { Button } from "./ui/button";

export function DetailNotFound({ backTo }: { backTo: "/creators" | "/tasks" }) {
  const { pathname, search } = useLocation();
  const navigate = useNavigate();
  const closeTab = useLayoutStore((state) => state.closeTab);
  const creator = backTo === "/creators";
  const Icon = creator ? UserRoundSearch : FileSearch;
  const list = navigationItemForPath(backTo).title;

  return (
    <section className="surface-panel flex min-h-72 flex-col items-center justify-center px-5 py-12 text-center sm:py-16">
      <div className="flex size-14 items-center justify-center rounded-full bg-accent/10 text-accent">
        <Icon aria-hidden className="size-7" strokeWidth={1.75} />
      </div>
      <div role="status">
        <h1 className="mt-4 text-xl font-semibold text-ink">
          {creator ? "找不到这位博主" : "找不到这条任务"}
        </h1>
        <p className="mt-2 text-sm leading-6 text-secondary text-pretty">
          链接可能已失效，请返回列表查找。
        </p>
      </div>
      <Button
        variant="primary"
        className="mt-6"
        onClick={() => {
          closeTab(pathname + search);
          void navigate(backTo, { replace: true });
        }}
      >
        <ArrowLeft aria-hidden />
        返回{list}
      </Button>
    </section>
  );
}
