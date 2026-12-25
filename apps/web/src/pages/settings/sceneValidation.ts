import type { ApiSchemas } from "../../api/client";
type Route = ApiSchemas["SceneRoute"];
type Profile = ApiSchemas["RequestProfile"];
export type ModelKey = "deepseek-flash" | "deepseek-pro";

function profileRoute(profile: Partial<Profile> | undefined, fallback: Profile): Profile {
  return {
    model: profile?.model === "pro" ? "pro" : "flash",
    thinking: typeof profile?.thinking === "boolean" ? profile.thinking : fallback.thinking,
    max_tokens: typeof profile?.max_tokens === "number" ? profile.max_tokens : fallback.max_tokens,
    timeout_seconds:
      typeof profile?.timeout_seconds === "number"
        ? profile.timeout_seconds
        : fallback.timeout_seconds,
    upgrade_chars:
      typeof profile?.upgrade_chars === "number" ? profile.upgrade_chars : fallback.upgrade_chars,
    comparisons:
      profile?.comparisons &&
      typeof profile.comparisons === "object" &&
      !Array.isArray(profile.comparisons)
        ? profile.comparisons
        : {},
  };
}

/** 以当前契约重建路由，丢弃旧草稿中的退役字段，避免提交时被后端拒绝。 */
export function editorRoute(
  scene: Pick<ApiSchemas["ModelScene"], "code" | "defaults">,
  policy: Pick<ApiSchemas["ExternalServicePolicy"], "routes">,
): Route {
  const current = policy.routes?.[scene.code] ?? scene.defaults;
  const fallback = scene.defaults;
  const base = profileRoute(current, fallback);
  if (scene.code !== "PT-010" || (!current.profiles && !fallback.profiles)) return base;
  const defaults = fallback.profiles;
  return {
    ...base,
    profiles: {
      chapter_page: profileRoute(
        current.profiles?.chapter_page ?? defaults?.chapter_page ?? base,
        defaults?.chapter_page ?? base,
      ),
      chapter_merge: profileRoute(
        current.profiles?.chapter_merge ?? defaults?.chapter_merge ?? base,
        defaults?.chapter_merge ?? base,
      ),
      overview: profileRoute(
        current.profiles?.overview ?? defaults?.overview ?? base,
        defaults?.overview ?? base,
      ),
      detail: profileRoute(
        current.profiles?.detail ?? defaults?.detail ?? base,
        defaults?.detail ?? base,
      ),
    },
  };
}

/** 统计固定按 Flash / Pro 两个模型分组，即使某一模型尚未发生调用也保留零值。 */
export type ModelSpend = {
  key: ModelKey;
  calls: number;
  tokens: number;
  audio_seconds: string | null;
  amount: string;
  currency: string;
};

export function spendByModel(
  scene: Pick<ApiSchemas["ModelScene"], "code" | "vision">,
  sceneSpend: readonly ApiSchemas["SceneSpend"][] | undefined,
): ModelSpend[] {
  const rows = (sceneSpend ?? []).filter((item) => item.code === scene.code);
  const keys: ModelKey[] = scene.vision ? ["deepseek-flash"] : ["deepseek-flash", "deepseek-pro"];
  return keys.map((key) => {
    // 后端按实际 model_id（deepseek-flash / deepseek-v4-pro）与币种分组，每模型取对应记录。
    const matched = rows.find((item) =>
      key === "deepseek-pro"
        ? /(?:^|[-_])pro(?:$|[-_])|v4-pro/i.test(item.model)
        : /flash/i.test(item.model),
    );
    return {
      key,
      calls: matched?.calls ?? 0,
      tokens: matched?.tokens ?? 0,
      audio_seconds: matched?.audio_seconds ?? null,
      amount: matched?.amount ?? "0",
      currency: matched?.currency ?? "CNY",
    };
  });
}
// 与后端 MAX_ROUTE_OUTPUT_TOKENS、OpenAPI SceneRoute.max_tokens 和 DeepSeek
// /models 公布的 deepseek-flash / deepseek-v4-pro 最大单次输出一致。
export const MAX_ROUTE_OUTPUT_TOKENS = 393216;

export type RouteErrors = Partial<
  Record<"max_tokens" | "timeout_seconds" | "upgrade_chars", string>
>;

export function routeErrors(route: Route): RouteErrors {
  const errors: RouteErrors = {};
  const votes = Object.values(route.comparisons);
  if (
    !Number.isInteger(route.max_tokens) ||
    route.max_tokens < 1 ||
    route.max_tokens > MAX_ROUTE_OUTPUT_TOKENS
  ) {
    errors.max_tokens = `请输入 1～${MAX_ROUTE_OUTPUT_TOKENS} 的整数。`;
  }
  if (
    !Number.isInteger(route.timeout_seconds) ||
    route.timeout_seconds < 1 ||
    route.timeout_seconds > 600
  ) {
    errors.timeout_seconds = "请输入 1～600 的整数。";
  }
  if (
    !Number.isInteger(route.upgrade_chars) ||
    route.upgrade_chars < 0 ||
    route.upgrade_chars > 1000000
  ) {
    errors.upgrade_chars = "请输入 0～1000000 的整数。";
  } else if (
    route.upgrade_chars > 0 &&
    votes.filter((value) => value === "pro").length <=
      votes.filter((value) => value === "flash").length
  ) {
    errors.upgrade_chars = "启用自动升级时，Pro 胜场须多于 Flash。";
  }
  return errors;
}

export function invalidRoute(route: Route): boolean {
  return (
    Object.keys(routeErrors(route)).length > 0 ||
    Object.values(route.profiles ?? {}).some(invalidRoute)
  );
}
