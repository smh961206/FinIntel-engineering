import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Save, Workflow } from "lucide-react";
import { useState } from "react";

import {
  loadExternalServices,
  publishExternalPolicy,
  type ServicePolicy,
} from "../api/externalServices";
import { ReadFailure } from "../components/ReadFailure";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "../components/ui/dialog";
import { InlineLoading } from "../components/ui/skeleton";
import { newIdempotencyKey } from "../lib/utils";
import { useSession } from "../session/SessionProvider";
import { useTabState } from "../stores/tabState";
import { SceneRouteEditor } from "./settings/SceneRoutes";
import { invalidRoute } from "./settings/sceneValidation";

function openPolicy(policy: ServicePolicy): ServicePolicy {
  return {
    ...policy,
    paused: false,
    disabled_provider_ids: [],
    disabled_service_keys: [],
    scope: "authorized",
    scope_ids: [],
    daily_limit: null,
    monthly_limit: null,
  };
}

export function PromptModelSettings({ templateKey }: { templateKey: string }) {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const query = useQuery({
    queryKey: ["external-services"],
    queryFn: ({ signal }) => loadExternalServices(signal),
    enabled: open,
  });
  const scene = query.data?.scenes?.find((item) => item.code === templateKey);
  const published = query.data?.published;
  const [draft, setDraft] = useTabState<ServicePolicy | null>(
    `prompt-scene-route-${templateKey}`,
    null,
  );
  const policy = draft ?? published?.policy;
  const route = scene && policy ? (policy.routes?.[scene.code] ?? scene.defaults) : null;
  const dirty =
    !!draft &&
    !!published &&
    JSON.stringify(draft.routes?.[templateKey] ?? null) !==
      JSON.stringify(published.policy.routes?.[templateKey] ?? null);
  const mutation = useMutation({
    mutationKey: ["save-draft", `prompt-scene-route-${templateKey}`],
    mutationFn: () => {
      if (!published || !policy) throw new Error("模型设置尚未读取");
      return publishExternalPolicy(
        published.revision,
        openPolicy({ ...published.policy, routes: policy.routes ?? {} }),
        csrfToken,
        newIdempotencyKey(),
      );
    },
    onSuccess: async () => {
      setDraft(null);
      setConfirm(false);
      await client.invalidateQueries({ queryKey: ["external-services"] });
    },
  });
  if (!templateKey.startsWith("PT-")) return null;
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next) {
          setConfirm(false);
          mutation.reset();
        }
      }}
    >
      <DialogTrigger asChild>
        <Button
          size="compact"
          variant="ghost"
          aria-label="模型设置"
          title="模型设置"
          className="px-2"
        >
          <Workflow />
          <span className="hidden @sm:inline">模型设置</span>
        </Button>
      </DialogTrigger>
      <DialogContent motion="right-sheet" className="w-[min(520px,calc(100vw-16px))]">
        <DialogHeader>
          <DialogTitle icon={Workflow}>模型设置</DialogTitle>
          <DialogDescription>
            按当前提示词模板分配模型和参数。保存后新任务使用新设置。
          </DialogDescription>
        </DialogHeader>
        <DialogBody>
          {query.isPending && <InlineLoading label="读取模型设置" />}
          {query.isError && (
            <ReadFailure
              name="模型设置"
              retry={() => {
                void query.refetch();
              }}
            />
          )}
          {query.data && !scene && (
            <p className="text-sm text-secondary">该模板没有可调整的模型场景。</p>
          )}
          {query.data && scene && policy && (
            <SceneRouteEditor
              scene={scene}
              data={query.data}
              policy={policy}
              update={(next) => setDraft(next)}
            />
          )}
          {route && invalidRoute(route) && (
            <p role="alert" className="mt-3 text-sm text-danger">
              请先修正输出上限、超时或升级条件。
            </p>
          )}
          {mutation.error && (
            <p role="alert" className="mt-3 text-sm text-danger">
              {mutation.error.message}
            </p>
          )}
          {confirm && (
            <p className="mt-3 rounded-md bg-surface-muted p-3 text-sm text-secondary">
              确认保存该模板的模型设置？已有调用记录保持不变。
            </p>
          )}
        </DialogBody>
        <DialogFooter>
          <DialogClose asChild>
            <Button>关闭</Button>
          </DialogClose>
          <Button
            variant="primary"
            disabled={!dirty || !route || invalidRoute(route) || mutation.isPending}
            loading={mutation.isPending}
            onClick={() => (confirm ? mutation.mutate() : setConfirm(true))}
          >
            <Save aria-hidden />
            {confirm ? "确认保存" : "保存设置"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
