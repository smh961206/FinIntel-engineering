import { describe, expect, it } from "vitest";
import { canReopenTab } from "./closedTabPath";
import { useLayoutStore } from "./layoutStore";

const uuid = "7eaa9a91-f599-47e5-8708-0116b86825ee";
const review = "reviewTask=" + uuid + "&reviewVersion=" + uuid + "&reviewTemplate=" + uuid;
const tab = (path: string) => ({ path, title: "不保存原始标题" });
const state = useLayoutStore.getState;

describe("关闭记录", () => {
  it("只保留最近二十个安全地址，手动打开相同对象即移出记录", () => {
    const paths = Array.from(
      { length: 23 },
      (_, i) => "/tasks/" + uuid.slice(0, -2) + String(i).padStart(2, "0"),
    );
    for (const path of paths) {
      state().openTab(tab(path));
      state().closeTab(path);
    }
    const latest = paths.slice(-20).reverse();
    expect(state().closedPaths).toEqual(latest);
    const saved = localStorage.getItem("finintel-layout-v1");
    expect(saved).not.toContain("closedPaths");
    expect(saved).not.toContain("不保存原始标题");
    const latestPath = "/tasks/" + uuid.slice(0, -2) + "22";
    expect(saved).not.toContain(latestPath);
    state().openTab(tab(latestPath + "?from=live&live_session_id=" + uuid));
    expect(state().closedPaths).toEqual(latest.slice(1));
  });

  it("关右侧、关其他与关全部按访问顺序找回，保留总览和未关闭的标签", () => {
    const { openTab, closeOtherTabs, closeAllTabs, closeRightTabs } = state();
    for (const path of ["/", "/tasks", "/contents", "/creators", "/live"]) openTab(tab(path));
    openTab(tab("/creators"));
    closeRightTabs("/missing");
    expect(state().closedPaths).toEqual([]);
    closeRightTabs("/contents");
    expect(state().tabs.map((t) => t.path)).toEqual(["/", "/tasks", "/contents"]);
    expect(state().closedPaths).toEqual(["/creators", "/live"]);
    closeOtherTabs("/contents");
    closeAllTabs();
    expect(state().closedPaths).toEqual(["/contents", "/tasks", "/creators", "/live"]);
    expect(state().tabs.map((t) => t.path)).toEqual(["/"]);
    expect(state().tabHistory).toEqual([]);
  });

  it("失效对象即使已手动关闭也不可恢复，重新进入设置替换旧分区记录", async () => {
    const { openTab, closeTab } = state();
    const path = "/creators/" + uuid;
    openTab(tab(path));
    closeTab(path);
    closeTab(path, "invalid");
    expect(state().closedPaths).toEqual([]);
    openTab(tab("/settings/billing?task=" + uuid));
    closeTab("/settings");
    openTab(tab("/settings/providers"));
    expect(state().closedPaths).toEqual([]);
    closeTab("/settings");
    expect(state().closedPaths).toEqual(["/settings/providers"]);
    localStorage.setItem(
      "finintel-layout-v1",
      JSON.stringify({
        state: { closedPaths: ["/reports"] },
        version: 0,
      }),
    );
    await useLayoutStore.persist.rehydrate();
    expect(state().closedPaths).toEqual([]);
  });

  it.each([
    "/live?monitor=all",
    "/notifications?filter=active",
    "/settings/billing?reservation=" + uuid,
    "/settings/providers?service=deepseek.flash",
    "/settings/runtime?service=deepseek.pro",
    "/settings/storage?tab=backups",
    "/settings/billing?tab=calls",
    "/settings/billing?tab=unknown",
    "/settings/platforms?platform=bilibili",
    "/settings/security",
    "/settings/health",
    "/tasks?from=overview&state=active",
    "/tasks?from=overview&state=active&kind=live.summary&search=1",
    "/tasks?state=failed&kind=live.summary&unrecovered=1&live_session_id=" + uuid + "&sequence=0",
    "/tasks/" + uuid + "?from=live&live_session_id=" + uuid,
    "/tasks/" + uuid + "?from=review-directory&" + review,
    "/prompts/" + uuid + "?view=history&" + review,
  ])("保留已登记范围 %s", (path) => expect(canReopenTab(path)).toBe(true));

  it.each([
    "/settings/providers?service=external",
    "/settings/platforms?platform=other",
    "/settings/runtime?service=deepseek.asr&key=fixture",
    "/settings/storage?tab=remove",
    "/settings/billing?tab=unknown&task=" + uuid,
    "/settings/security?session=fixture",
    "/settings/providers?service=deepseek&service=tushare",
    "/settings/providers?service=deepseek&key=fixture",
    "/",
    "//tasks",
    "/unknown",
    "/tasks/../live",
    "/\\example.org",
    "/tasks#token",
    "/tasks?kind=constructor",
    "/live?monitor=all&token=value",
    "/tasks?live_session_id=bad",
    "/tasks?sequence=0",
    "/tasks?from=overview",
    "/tasks?from=overview&state=failed",
    "/tasks?from=overview&state=active&search=text",
    "/tasks?from=overview&state=active&live_session_id=" + uuid,
    "/tasks?state=failed&state=active",
    "/settings/providers?key=secret",
    "/settings/billing?task=" + uuid + "&reservation=" + uuid,
    "/tasks/" + uuid + "?from=https%3A%2F%2Fexample.org",
    "/prompts/" + uuid + "?view=history&" + review.slice(0, -1) + "1",
    "/prompts?view=history&body=abc",
    "/glossary/x",
    "/creators/" + uuid + "/extra",
  ])("跳过未登记或无法安全恢复的地址 %s", (path) => expect(canReopenTab(path)).toBe(false));
});
