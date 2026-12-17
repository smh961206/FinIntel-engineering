const { chromium } = require(process.argv[3]);
const assert = require("node:assert/strict");
(async () => {
  const browser = await chromium.launch({
    channel: "chrome",
    chromiumSandbox: true,
  });
  try {
    const page = await browser.newPage({
      viewport: { width: 1360, height: 900 },
    });
    page.setDefaultTimeout(4500);
    const errors = [];
    page.on("pageerror", (e) => {
      errors.push(e);
      console.log(e.message);
    });
    await page.goto("http://127.0.0.1:" + process.argv[2]);
    await page.waitForSelector("textarea");
    const draft = await page.inputValue("textarea");
    assert(draft.length > 0);
    assert.equal(
      await page.evaluate(async () => (await fetch("/progress")).status),
      403,
    );
    await page.click("#play");
    await page.waitForFunction(() =>
      document.querySelector("#time").textContent.startsWith("00:01"),
    );
    await page.click("#play");
    await page.selectOption("#speed", ".75");
    await page.fill("textarea", "复核样本");
    await page.locator("textarea").selectText();
    await page.getByText("添加选中文字", { exact: true }).click();
    assert.equal(await page.inputValue("#form input"), "复核样本");
    await page.getByText("无金融实体", { exact: true }).click();
    await page.click("#next");
    await page.waitForFunction(() =>
      document.querySelector("#position").textContent.startsWith("2 /"),
    );
    await page.fill("textarea", "临时草稿");
    await page.waitForFunction(() =>
      document.querySelector("#status").textContent.includes("已保存"),
    );
    await page.reload();
    await page.waitForSelector("textarea");
    assert.equal(await page.inputValue("textarea"), "临时草稿");
    await page.click("#later");
    await page.click("#groups button:nth-child(2)");
    await page.waitForFunction(() =>
      document.querySelector("#badge").textContent.includes("独立盲听"),
    );
    assert.equal(await page.inputValue("textarea"), "");
    await page.click("#groups button:nth-child(3)");
    await page.waitForSelector("#photo");
    await page.waitForFunction(
      () => document.querySelector("#photo").naturalWidth > 0,
    );
    await page.click("#more");
    assert.equal(await page.innerText("#scale"), "1.5×");
    assert(await page.locator("#hints").isHidden());
    const readouts = await page.locator(".numbers input").all();
    for (const [i, inp] of readouts.entries())
      await inp.fill(i % 2 ? "元" : "-100.00");
    const previousKey = await page.innerText("#key");
    await page.click("#next");
    await page.waitForFunction(
      (prev) => document.querySelector("#key").textContent !== prev,
      previousKey,
    );
    await page.waitForFunction(
      () => document.querySelector("#photo").naturalWidth > 0,
    );
    await page.click("#expand");
    await page.keyboard.press("Escape");
    await page.setViewportSize({ width: 390, height: 810 });
    assert(await page.evaluate(() => document.body.scrollWidth <= innerWidth));
    await page.click("#guide");
    await page.click("#manual button");
    await page.click("#groups button:nth-child(1)");
    await page.waitForSelector("textarea");
    await page.waitForTimeout(120);
    assert(await page.evaluate(() => document.body.scrollWidth <= innerWidth));
    const downloaded = page.waitForEvent("download");
    await page.click("#export");
    const output = await downloaded;
    assert.equal(output.suggestedFilename(), "FinIntel-复核结果.md");
    await output.delete();
    assert.deepEqual(errors, []);
    console.log("浏览器复核通过");
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
