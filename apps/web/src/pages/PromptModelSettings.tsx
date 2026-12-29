import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Save, TriangleAlert, Workflow } from "lucide-react";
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

type RouteDraft = { base: number; route: ReturnType<typeof editorRoute> };

function ResetRoute({ reset }: { reset: () => void }) {
  return (
    <Dialog>
      <DialogTrigger asChild>
        <Button size="compact" variant="secondary">
          放弃本机修改
        </Button>
      </DialogTrigger>
      <DialogContent variant="confirm">
        <DialogHeader>
          <DialogTitle icon={TriangleAlert}>放弃本机修改？</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <DialogDescription>
            仅清除此模板未保存的模型设置，已发布的设置不受影响。
          </DialogDescription>
        </DialogBody>
        <DialogFooter>
          <DialogClose asChild>
            <Button>取消</Button>
          </DialogClose>
          <DialogClose asChild>
            <Button variant="danger" onClick={reset}>
              确认放弃
            </Button>
          </DialogClose>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function PromptModelSettings({ templateKey }: { templateKey: string }) {
  const { csrfToken, isCurrentSession } = useSession();
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [openedWith, setOpenedWith] = useState(0);
  const query = useQuery({
    queryKey: ["external-services"],
    queryFn: ({ signal }) => loadExternalServices(signal),
    enabled: open,
    staleTime: 0,
  });
  const scene = query.data?.scenes?.find((item) => item.code === templateKey);
  const published = query.data?.published;
  // 旧副本含整份调用策略。只读当前模板的路由，下一次编辑起只记录本模板和发布基线。
  const [draft, setDraft] = useTabState<RouteDraft | ServicePolicy | null>(
    `prompt-scene-route-${templateKey}`,
    null,
  );
  const current = draft && "route" in draft ? draft : null;
  const local =
    current?.route ?? (draft && "routes" in draft ? draft.routes[templateKey] : undefined);
  const stale = !!current && current.base !== published?.revision;
  const policy =
    published && local
      ? { ...published.policy, routes: { [templateKey]: local } }
      : published?.policy;
  const route = scene && policy ? editorRoute(scene, policy) : null;
  const prefilled =
    !!route?.profiles && !!published && !published.policy.routes?.[templateKey]?.profiles;
  const dirty =
    prefilled ||
    (!!current &&
      !!published &&
      JSON.stringify(current.route) !==
        JSON.stringify(published.policy.routes?.[templateKey] ?? null));
  // 首次打开需重新检查可读性。后台刷新时只暂停保存，保留已核验表单的焦点。
  const checking =
    query.isPending || (query.fetchStatus !== "idle" && query.dataUpdatedAt === openedWith);
  const editable = query.isSuccess && !checking && !stale;
  const ready = editable && query.fetchStatus === "idle";
  const mutation = useMutation({
    mutationKey: ["save-draft", `prompt-scene-route-${templateKey}`],
    mutationFn: () => {
      if (!ready || !published || !route) throw new Error("模型设置尚未读取");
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
        if (next) setOpenedWith(query.dataUpdatedAt);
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
      <DialogContent motion="right-sheet" className="w-[min(600px,100vw)]">
        <DialogHeader>
          <DialogTitle icon={Workflow}>模型设置</DialogTitle>
          <DialogDescription>
            {prefilled
              ? "已预填四个阶段的推荐值。保存后仅对新任务生效。"
              : "保存后仅对使用此模板的新任务生效。"}
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="px-4 sm:px-5">
          {checking && <InlineLoading label="读取模型设置" />}
          {query.isError && (
            <ReadFailure
              name="模型设置"
              retry={() => {
                void query.refetch();
              }}
            />
          )}
          {editable && !scene && (
            <p className="text-sm text-secondary">该模板没有可调整的模型场景。</p>
          )}
          {query.isSuccess && !checking && stale && published && (
            <div className="space-y-3 p-3">
              <p role="alert" className="text-sm text-warning">
                模型设置已更新至 V{published.revision}。本机修改基于 V{current.base}
                ，请放弃旧修改后重新编辑。
              </p>
              <ResetRoute reset={() => setDraft(null)} />
            </div>
          )}
          {editable && scene && policy && published && (
            <SceneRouteEditor
              scene={scene}
              data={query.data}
              policy={policy}
              update={(next) => {
                const nextRoute = editorRoute(scene, next);
                const original = editorRoute(scene, published.policy);
                setDraft(
                  JSON.stringify(nextRoute) === JSON.stringify(original)
                    ? null
                    : { base: published.revision, route: nextRoute },
                );
              }}
            />
          )}
        </DialogBody>
        <DialogFooter className="px-4 sm:px-5">
          {mutation.error ? (
            <p role="alert" className="w-full text-sm wrap-anywhere text-danger">
              {mutation.error.message}
            </p>
          ) : editable && dirty ? (
            <span className="mr-auto text-xs text-warning">未保存修改</span>
          ) : null}
          <DialogClose asChild>
            <Button>关闭</Button>
          </DialogClose>
          <Button
            variant="primary"
            disabled={!ready || !dirty || !route || invalidRoute(route) || mutation.isPending}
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
