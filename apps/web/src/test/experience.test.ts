import { readFileSync, readdirSync } from "node:fs";
import { resolve } from "node:path";
import ts from "typescript";
import { expect, it } from "vitest";
import tokens from "../../../../docs/design/design-tokens.json";
import { navigationItems } from "../components/navigation";
import { settingsSections } from "../components/settingsNavigation";

const design = resolve(process.cwd(), "../../docs/design");
const read = (file: string) => readFileSync(file, "utf8");
const experience = read(resolve(design, "experience.md"));
const rows = experience.split("\n").filter((line) => line.startsWith("| ") && line.includes("UI-"));

function routePaths() {
  const paths = new Set(
    navigationItems.filter((item) => item.plannedDescription).map((item) => item.path),
  );
  const file = ts.createSourceFile(
    "appRouter.tsx",
    read("src/appRouter.tsx"),
    ts.ScriptTarget.Latest,
    true,
    ts.ScriptKind.TSX,
  );
  function visit(node: ts.Node) {
    if (
      (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) &&
      node.tagName.getText(file) === "Route"
    ) {
      for (const attr of node.attributes.properties) {
        if (!ts.isJsxAttribute(attr)) continue;
        const name = attr.name.getText(file);
        if (name === "index") paths.add("/");
        if (name !== "path" || !attr.initializer) continue;
        if (ts.isStringLiteral(attr.initializer)) {
          const path = attr.initializer.text;
          paths.add(path === "*" || path.startsWith("/") ? path : "/" + path);
        } else {
          // 计划页由 navigationItems 展开，其他动态入口须补充提取规则。
          expect(attr.initializer.getText(file)).toBe("{path}");
        }
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(file);
  for (const item of settingsSections) paths.add("/settings/" + item.key);
  return [...paths].sort();
}

it("每条路由和设置分区有且只有一份用户路径，设计与验收编号双向覆盖", () => {
  const paths: string[] = [];
  const ids = new Set<string>();
  for (const row of rows) {
    const cells = row
      .split("|")
      .slice(1, -1)
      .map((cell) => cell.trim());
    expect(cells, row).toHaveLength(5);
    expect(
      cells.every((cell) => cell && !/^(待定|无|TODO|—)$/.test(cell)),
      row,
    ).toBe(true);
    paths.push(...Array.from((cells[0] ?? "").matchAll(/\x60([^\x60]+)\x60/g), (m) => m[1] ?? ""));
    for (const id of (cells[4] ?? "").split("、")) ids.add(id);
  }
  expect(paths.sort(), "更新 docs/design/experience.md 的入口、操作与失败恢复").toEqual(
    routePaths(),
  );
  const scenarios = read(resolve(design, "ui-ux.md")).matchAll(/^\| \[?(UI-\d+)\b/gm);
  expect([...ids].sort()).toEqual(Array.from(scenarios, (m) => m[1]).sort());
});

it("浅色、深色和圆角与设计变量一致", () => {
  const css = read("src/styles.css");
  for (const [theme, palette] of Object.entries(tokens.color)) {
    const block = css.split(theme === "light" ? ":root {" : ".dark {")[1]?.split("}")[0] ?? "";
    for (const [key, value] of Object.entries(palette)) {
      const variable = "--fi-" + key.replace(/[A-Z]/g, (letter) => "-" + letter.toLowerCase());
      expect(block.toLowerCase(), theme + " " + key).toContain(
        variable + ": " + value.toLowerCase() + ";",
      );
    }
  }
  for (const key of ["control", "panel", "dialog"] as const)
    expect(css).toContain("--radius-" + key + ": " + String(tokens.radius[key]) + "px;");
});

it("新增业务页面用语义色，固定媒体色与平台标识的例外须登记", () => {
  const rules = read(resolve(design, "web-consistency.md"));
  const files = readdirSync("src", { recursive: true, encoding: "utf8" });
  const fixed =
    /\b(?:text|bg|border|ring|fill|stroke)-(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-\d{2,3}\b|#[\da-f]{6}\b/i;
  const exceptions = new Set([
    "components/PlatformAuthStatus.tsx",
    "components/PlatformLogo.tsx",
    "components/themeController.tsx",
    "pages/live/Playback.tsx",
    "pages/live/PlaybackRail.tsx",
    "pages/live/BookmarkActions.tsx",
    "pages/live/ReadingItems.tsx",
    "pages/live/ReadingNavigation.tsx",
  ]);
  for (const file of files) {
    if (!file.endsWith(".tsx") || file.includes(".test.") || file.startsWith("test/")) continue;
    if (!fixed.test(read(resolve("src", file)))) continue;
    expect(exceptions.has(file), file + " 请改用语义色").toBe(true);
    expect(rules).toContain(file);
  }
});
