import { expect, it } from "vitest";
import { validProfileUrl } from "./creatorConfig";

it.each([
  ["bilibili", "https://space.bilibili.com/123?from=share"],
  ["bilibili", "https://m.bilibili.com/space/123/"],
  ["bilibili", "https://b23.tv/Ab_C-3"],
  ["douyin", "https://v.douyin.com/Ab-C_3/?from=share"],
  ["douyin", "https://www.douyin.com/user/sec_1?share=1#info"],
  ["douyin", "https://m.douyin.com/user/sec_1"],
] as const)("绑定与换绑接受 %s 的主页分享链接 %s", (site, link) => {
  expect(validProfileUrl(site, link)).toBe(true);
  expect(validProfileUrl(site === "douyin" ? "bilibili" : "douyin", link)).toBe(false);
});

it.each([
  "https://b23.tv.bad.example/id",
  "https://b23.tv/id/extra",
  "https://b23.tv@other.example/id",
  "https://live.bilibili.com/12",
])("拒绝非主页入口 %s", (value) => {
  expect(validProfileUrl("bilibili", value)).toBe(false);
});
