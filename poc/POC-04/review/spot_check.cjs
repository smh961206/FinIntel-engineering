const { JSDOM } = require("../../../apps/web/node_modules/jsdom");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const file = path.resolve(
  __dirname,
  "../../../data/poc04/codex-review-v1/重点抽检.html",
);
const source = fs.readFileSync(file, "utf8");
const { window: w } = new JSDOM(source, {
  url: "https://test.invalid",
  runScripts: "outside-only",
});
const d = w.document;
assert.equal(d.querySelectorAll("audio").length, 12);
assert.equal(d.querySelectorAll("img").length, 4);
for (const e of d.querySelectorAll("[src]"))
  assert.ok(
    fs.existsSync(path.resolve(path.dirname(file), e.getAttribute("src"))),
  );
const start = () => w.eval(d.querySelector("script").textContent);
start();
const buttons = d.querySelectorAll("article button"),
  input = d.querySelector("textarea");
const summary = () => d.querySelector("#summary").textContent;
buttons[0].click();
assert.match(summary(), /确认 1/);
buttons[1].click();
assert.match(summary(), /纠正 0/);
input.value = "待核";
input.dispatchEvent(new w.Event("input"));
buttons[2].click();
assert.match(summary(), /已判定 0 .*存疑 1/);
input.value = "";
start();
assert.equal(input.value, "待核");
buttons[1].click();
assert.match(summary(), /纠正 1/);
let exported;
w.Blob = Blob;
w.URL.createObjectURL = (b) => {
  exported = b;
  return "blob:test";
};
w.URL.revokeObjectURL = () => {};
w.HTMLAnchorElement.prototype.click = () => {};
d.querySelector("#export").click();
exported.text().then((t) => {
  assert.match(t, /已纠正\n\n    待核/);
  assert.equal(t.match(/^## /gm).length, 16);
  console.log("抽检页测试通过");
});
