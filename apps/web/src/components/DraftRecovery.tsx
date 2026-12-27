import { PanelLoading } from "./Loading";
import { ReadFailure } from "./ReadFailure";
import { Button } from "./ui/button";

/** 只用于已写入服务端的版本。放弃查看不触发服务端丢弃或发布。 */
export function DraftRecovery({
  pending,
  retry,
  onReturn,
  destination,
}: {
  pending: boolean;
  retry: () => void;
  onReturn: () => void;
  destination: "词库" | "设置";
}) {
  if (pending) return <PanelLoading label={"正在核对" + destination + "草稿"} />;
  return (
    <div className="surface-panel flex flex-wrap items-center justify-between gap-3 p-4">
      <ReadFailure
        name={destination + "草稿"}
        message="无法核实上次的草稿，可能已丢弃或无权查看。"
        retry={retry}
      />
      <Button onClick={onReturn}>返回当前{destination}</Button>
    </div>
  );
}
