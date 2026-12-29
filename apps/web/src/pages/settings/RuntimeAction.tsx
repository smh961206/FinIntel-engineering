import { useIsMutating } from "@tanstack/react-query";
import { SlidersHorizontal } from "lucide-react";
import { useState } from "react";
import type {
  ExternalServicesState,
  RuntimeServiceKey,
  ServiceCatalogEntry,
  RuntimeServiceState,
} from "../../api/externalServices";
import { Button } from "../../components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "../../components/ui/dialog";
import { ServiceRuntimeConfig } from "./ServiceRuntimeConfig";
export function RuntimeAction({
  service,
  serviceKey,
  state,
  activity,
}: {
  service: ServiceCatalogEntry;
  serviceKey: RuntimeServiceKey;
  state: RuntimeServiceState | undefined;
  activity: ExternalServicesState["activity"] | undefined;
}) {
  const [edit, setEdit] = useState(false);
  const saving =
    useIsMutating({ mutationKey: ["save-draft", "service-runtime-draft:" + serviceKey] }) > 0;
  const editable =
    (!!state && state.published.key === serviceKey) || (!state && serviceKey === "deepseek.pro");
  return editable ? (
    <Dialog
      open={edit}
      onOpenChange={(value) => {
        if (!saving) setEdit(value);
      }}
    >
      <DialogTrigger asChild>
        <Button
          size="compact"

          aria-label={service.name + " 编辑参数"}
          className="pointer-coarse:min-h-11"
        >
          编辑参数
        </Button>
      </DialogTrigger>
      {edit && (
        <DialogContent
          motion="right-sheet"
          className="w-full sm:w-[min(42rem,100vw)]"
          onInteractOutside={(event) => event.preventDefault()}
        >
          <DialogHeader>
            <DialogTitle icon={SlidersHorizontal}>{service.name} 参数</DialogTitle>
            <DialogDescription>
              发布前可核对差异。关闭后保留本标签内未发布的参数。
            </DialogDescription>
          </DialogHeader>
          <DialogBody>
            <ServiceRuntimeConfig serviceKey={serviceKey} activity={activity} />
          </DialogBody>
        </DialogContent>
      )}
    </Dialog>
  ) : (
    <span tabIndex={-1} className="text-xs text-warning">
      配置不完整，暂不可编辑
    </span>
  );
}
