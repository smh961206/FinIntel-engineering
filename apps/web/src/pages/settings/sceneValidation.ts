import type { ApiSchemas } from "../../api/client";
type Route = ApiSchemas["SceneRoute"];
// 与后端 MAX_ROUTE_OUTPUT_TOKENS、OpenAPI SceneRoute.max_tokens 和 DeepSeek
// /models 公布的 deepseek-flash / deepseek-v4-pro 最大单次输出一致。
export const MAX_ROUTE_OUTPUT_TOKENS = 393216;

export function invalidRoute(route: Route) {
  const votes = Object.values(route.comparisons);
  return (
    !Number.isInteger(route.max_tokens) ||
    route.max_tokens < 1 ||
    route.max_tokens > MAX_ROUTE_OUTPUT_TOKENS ||
    !Number.isInteger(route.timeout_seconds) ||
    route.timeout_seconds < 1 ||
    route.timeout_seconds > 600 ||
    !Number.isInteger(route.upgrade_chars) ||
    route.upgrade_chars < 0 ||
    route.upgrade_chars > 1000000 ||
    (route.upgrade_chars > 0 &&
      votes.filter((v) => v === "pro").length <= votes.filter((v) => v === "flash").length)
  );
}
