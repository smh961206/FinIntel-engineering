// 仅供回环演练，构建产物通过管道交给临时服务。
import process from "node:process";
import { build } from "vite";
const result = await build({
  logLevel: "silent",
  define: { "process.env.NODE_ENV": JSON.stringify("production") },
  publicDir: false,
  build: {
    write: false,
    sourcemap: false,
    rolldownOptions: { output: { codeSplitting: false } },
    lib: { entry: "src/handoffTrial.tsx", name: "HandoffTrial", formats: ["iife"] },
  },
});
const output = [result].flat().flatMap((bundle) => bundle.output);
const js = output.find((item) => item.type === "chunk").code;
const css = output.find((item) => item.fileName.endsWith(".css")).source;
process.stdout.write(
  (
    "const sheet=document.createElement('style');sheet.textContent=" +
    JSON.stringify(css) +
    ";document.head.append(sheet);\n" +
    js
  ).replace(/<\/script/gi, "<\\/script"),
);
