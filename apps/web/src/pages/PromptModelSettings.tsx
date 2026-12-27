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
import { editorRoute, invalidRoute } from "./settings/sceneValidation";

export function PromptModelSettings({ templateKey }: { templateKey: string }) {
  const { csrfToken, isCurrentSession } = useSession();
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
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
  const route = scene && policy ? editorRoute(scene, policy) : null;
  const prefilled =
    !!route?.profiles && !!published && !published.policy.routes?.[templateKey]?.profiles;
  const dirty =
    prefilled ||
    (!!draft &&
      !!published &&
      JSON.stringify(draft.routes?.[templateKey] ?? null) !==
        JSON.stringify(published.policy.routes?.[templateKey] ?? null));
  const mutation = useMutation({
    mutationKey: ["save-draft", `prompt-scene-route-${templateKey}`],
    mutationFn: () => {
      if (!published || !route) throw new Error("模型设置尚未读取");
      return publishExternalPolicy(
        published.revision,
        { ...published.policy, routes: { ...published.policy.routes, [templateKey]: route } },
        csrfToken,
        newIdempotencyKey(),
      );
    },
    onSuccess: async () => {
      if (!isCurrentSession()) return;
      setDraft(null);
      setOpen(false);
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
          <span className="hidden sm:inline">模型设置</span>
        </Button>
      </DialogTrigger>
      <DialogContent motion="right-sheet" className="w-[min(560px,calc(100vw-16px))]">
        <DialogHeader>
          <DialogTitle icon={Workflow}>模型设置</DialogTitle>
          <DialogDescription>
            {prefilled
              ? "已预填四类推荐策略。保存后新任务使用这些设置。"
              : "按当前提示词模板分配模型和参数。保存后新任务使用新设置。"}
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
          {mutation.error && (
            <p role="alert" className="mt-3 text-sm text-danger">
              {mutation.error.message}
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
            onClick={() => mutation.mutate()}
          >
            <Save aria-hidden />
            保存设置
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
