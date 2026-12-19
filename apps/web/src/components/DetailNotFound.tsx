import { X, FileSearch, VideoOff, UserRoundSearch } from "lucide-react";
import { useCloseDetailTab } from "../stores/useCloseDetailTab";
import { Button } from "./ui/button";

export function DetailNotFound({ backTo }: { backTo: "/creators" | "/tasks" | "/live" }) {
  const closeDetailTab = useCloseDetailTab();
  const { Icon, title } = {
    "/creators": { Icon: UserRoundSearch, title: "找不到这位博主" },
    "/tasks": { Icon: FileSearch, title: "找不到这条任务" },
    "/live": { Icon: VideoOff, title: "找不到这场直播" },
  }[backTo];

  return (
    <section className="surface-panel flex min-h-72 flex-col items-center justify-center px-5 py-12 text-center sm:py-16">
      <div className="flex size-14 items-center justify-center rounded-full bg-accent/10 text-accent">
        <Icon aria-hidden className="size-7" strokeWidth={1.75} />
      </div>
      <div role="status">
        <h1 className="mt-4 text-xl font-semibold text-ink">{title}</h1>
        <p className="mt-2 text-sm leading-6 text-secondary text-pretty">
          链接可能已失效，请关闭此标签页。
        </p>
      </div>
      <Button variant="primary" className="mt-6" onClick={() => closeDetailTab(backTo)}>
        <X aria-hidden />
        关闭标签页
      </Button>
    </section>
  );
}
