import type { ApiSchemas } from "../../api/client";
type Route = ApiSchemas["SceneRoute"];

export function editorRoute(
  scene: ApiSchemas["ModelScene"],
  policy: ApiSchemas["ExternalServicePolicy"],
): Route {
  const current = policy.routes?.[scene.code] ?? scene.defaults;
  if (scene.code !== "PT-010" || current.profiles || !scene.defaults.profiles) return current;
  return { ...current, profiles: scene.defaults.profiles };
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
