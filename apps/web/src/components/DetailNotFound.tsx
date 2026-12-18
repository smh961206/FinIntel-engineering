import { ArrowLeft, FileSearch, VideoOff, UserRoundSearch } from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";
import { useLayoutStore } from "../stores/layoutStore";
import { navigationItemForPath } from "./navigation";
import { Button } from "./ui/button";

export function DetailNotFound({ backTo }: { backTo: "/creators" | "/tasks" | "/live" }) {
  const { pathname, search } = useLocation();
  const navigate = useNavigate();
  const closeTab = useLayoutStore((state) => state.closeTab);
  const { Icon, title } = {
    "/creators": { Icon: UserRoundSearch, title: "找不到这位博主" },
    "/tasks": { Icon: FileSearch, title: "找不到这条任务" },
    "/live": { Icon: VideoOff, title: "找不到这场直播" },
  }[backTo];
  const list = navigationItemForPath(backTo).title;

  return (
    <section className="surface-panel flex min-h-72 flex-col items-center justify-center px-5 py-12 text-center sm:py-16">
      <div className="flex size-14 items-center justify-center rounded-full bg-accent/10 text-accent">
        <Icon aria-hidden className="size-7" strokeWidth={1.75} />
      </div>
      <div role="status">
        <h1 className="mt-4 text-xl font-semibold text-ink">{title}</h1>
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
