import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../../App";
import type { RuntimeSettings, RuntimeSettingWrite } from "../../api/system";
import { sessionFixture } from "../../test/fixtures";
import { server } from "../../test/server";

function setup(failure?: "conflict" | "uncertain") {
  const url = "*/api/v1/system/runtime-settings";
  const state: RuntimeSettings = {
    revision: 0,
    history: [],
    rules: [
      { key: "poll_seconds", value: 5, default_value: 5, minimum: 5, maximum: 60 },
      { key: "asr_per_session", value: 4, default_value: 4, minimum: 1, maximum: 6 },
      { key: "ai_retries", value: 3, default_value: 3, minimum: 0, maximum: 3 },
    ],
  };
  const writes: RuntimeSettingWrite[] = [];
  const keys: (string | null)[] = [];
  const csrf: (string | null)[] = [];
  server.use(
    http.get(url, () => HttpResponse.json(state)),
    http.post(url, async ({ request }) => {
      const body = (await request.json()) as RuntimeSettingWrite;
      writes.push(body);
      keys.push(request.headers.get("Idempotency-Key"));
      csrf.push(request.headers.get("X-CSRF-Token"));
      const rule = state.rules.find((item) => item.key === body.key);
      if (!rule) throw Error("缺少规则");
      if (failure === "conflict") {
        state.revision += 1;
        rule.value = 11;
        return HttpResponse.json({ title: "已更新" }, { status: 409 });
      }
      if (failure === "uncertain" && writes.length === 1)
        return HttpResponse.json({ title: "回执不可用" }, { status: 503 });
      state.revision++;
      state.history.unshift({
        key: body.key,
        previous: rule.value,
        value: body.value,
        revision: state.revision,
        changed_at: new Date().toISOString(),
      });
      rule.value = body.value;
      return HttpResponse.json(state);
    }),
  );
  const user = userEvent.setup();
  window.history.replaceState({}, "", "/settings/runtime");
  render(<App />);
  return { user, writes, keys, csrf };
}

it("原地校验、取消并按版本保存，确认后以新版本恢复，绝不提供停录入口", async () => {
  const { user, writes, keys, csrf } = setup();
  const edit = await screen.findByRole("button", { name: "修改开播检测间隔" });
  await user.click(edit);
  const field = screen.getByRole("spinbutton", { name: "开播检测间隔" });
  expect(field).toHaveFocus();
  await user.clear(field);
  await user.type(field, "4");
  expect(screen.getByRole("button", { name: "保存" })).toBeDisabled();
  await user.keyboard("{Escape}");
  expect(writes).toEqual([]);
  await waitFor(() => expect(edit).toHaveFocus());
  await user.click(edit);
  await user.clear(screen.getByRole("spinbutton"));
  await user.type(screen.getByRole("spinbutton"), "15{Enter}");
  expect(await screen.findByText(/开播检测间隔已保存为 15 秒/)).toBeVisible();
  expect(screen.getByText("15 秒")).toBeVisible();
  expect(screen.queryByText(/已加载|全部生效/)).toBeNull();
  await user.click(screen.getByText("变更记录与恢复"));
  await user.click(screen.getByRole("button", { name: "恢复原值" }));
  expect(writes).toHaveLength(1);
  await user.click(screen.getByRole("button", { name: "确认恢复" }));
  expect(await screen.findByText("5 秒")).toBeVisible();
  expect(writes).toEqual([
    { base_revision: 0, key: "poll_seconds", value: 15 },
    { base_revision: 1, key: "poll_seconds", value: 5 },
  ]);
  expect(csrf).toEqual([sessionFixture.csrf_token, sessionFixture.csrf_token]);
  expect(keys.every(Boolean)).toBe(true);
  expect(new Set(keys).size).toBe(2);
  expect(screen.queryByRole("button", { name: /停止录制|重启录制/ })).toBeNull();
  expect(window.location.pathname).toBe("/settings/runtime");
});

it("其他窗口已经修改时保留输入和最新值，不能用旧版本覆盖", async () => {
  const { user, writes } = setup("conflict");
  await user.click(await screen.findByRole("button", { name: "修改开播检测间隔" }));
  const field = screen.getByRole("spinbutton");
  await user.clear(field);
  await user.type(field, "25{Enter}");
  expect(await screen.findByText(/已在其他窗口更新/)).toBeVisible();
  expect(await screen.findByText("11 秒")).toBeVisible();
  expect(field).toHaveValue(25);
  expect(screen.getByRole("button", { name: "保存" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "取消" }));
  expect(writes).toHaveLength(1);
});

it("收不到回执时保留重试键，零次重试是有效值", async () => {
  const { user, keys } = setup("uncertain");
  await user.click(await screen.findByRole("button", { name: "修改分析失败后重试" }));
  const field = screen.getByRole("spinbutton");
  await user.clear(field);
  await user.type(field, "0{Enter}");
  expect(await screen.findByText(/未能确认保存结果/)).toBeVisible();
  expect(field).toHaveValue(0);
  await user.click(screen.getByRole("button", { name: "保存" }));
  expect(await screen.findByText("0 次")).toBeVisible();
  expect(keys).toHaveLength(2);
  expect(keys[0]).toBe(keys[1]);
});

it("旧服务参数地址只定位对应服务，不自动打开编辑表单", async () => {
  window.history.replaceState({}, "", "/settings/runtime?service=deepseek");
  render(<App />);
  const key = await screen.findByRole("button", { name: "DeepSeek 管理密钥" });
  await waitFor(() => expect(key).toHaveFocus());
  expect(window.location.pathname + window.location.search).toBe(
    "/settings/providers?service=deepseek",
  );
  expect(screen.queryByRole("dialog")).toBeNull();
});
