import { readFileSync, writeFileSync } from "node:fs";
import { build } from "vite";

const [, , source, destination] = process.argv;
if (!source || !destination) throw new Error("需要离线投影 JSON 和新 HTML 文件路径");
const data = JSON.parse(readFileSync(source, "utf8"));
if (data.simulated !== true) throw new Error("只允许离线样本");
const output = await build({
  define: { "process.env.NODE_ENV": JSON.stringify("production") },
  build: {
    write: false,
    sourcemap: false,
    rolldownOptions: { output: { codeSplitting: false } },
    lib: { entry: "src/summaryPreview.tsx", name: "SummaryPreview", formats: ["iife"] },
  },
});
const chunks = [output].flat().flatMap((item) => item.output);
const scripts = chunks.filter((item) => item.type === "chunk");
const css = chunks.filter((item) => item.type === "asset" && item.fileName.endsWith(".css"));
if (scripts.length !== 1 || css.length !== 1) throw new Error("预览构建产物数量异常");
const html = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<title>FinIntel · 直播回顾（离线标注）</title>
<style>${css[0].source} body{overflow:auto;background:var(--fi-surface-muted)}</style></head>
<body><main id="root"></main><script type="application/json" id="sample">${JSON.stringify(data).replaceAll("<", "\\u003c")}</script>
<script>${scripts[0].code.replace(/<\/script/gi, "<\\/script")}</script></body></html>`;
writeFileSync(destination, html, { flag: "wx", mode: 0o600 });
