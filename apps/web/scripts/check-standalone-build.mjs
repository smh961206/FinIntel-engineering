// 两个离线演练入口都必须能在主站分包配置下独立构建。
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import assert from "node:assert/strict";

const cwd = new URL("../", import.meta.url);
test("总结预览输出单文件，交接演练输出内嵌脚本", () => {
  const dir = mkdtempSync(join(tmpdir(), "finintel-preview-"));
  try {
    const sample = join(dir, "sample.json");
    const html = join(dir, "summary.html");
    writeFileSync(sample, JSON.stringify({ simulated: true }));
    execFileSync(process.execPath, ["scripts/build-summary-preview.mjs", sample, html], { cwd });
    const preview = readFileSync(html, "utf8");
    assert.match(preview, /id="sample"/);
    assert.doesNotMatch(preview, /<script src=/);
    const script = execFileSync(process.execPath, ["build-handoff.mjs"], {
      cwd,
      encoding: "utf8",
      maxBuffer: 8 * 1024 * 1024,
    });
    assert.match(script, /document\.head\.append/);
    assert.match(script, /HandoffTrial/);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
