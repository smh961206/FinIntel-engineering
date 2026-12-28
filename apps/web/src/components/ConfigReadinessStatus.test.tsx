import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { MemoryRouter } from "react-router-dom";
import { expect, it } from "vitest";

import { deepSeekCredentialFixture, financialCredentialsFixture } from "../test/fixtures";
import { versionStatus } from "../pages/settings/configReadiness";
import { server } from "../test/server";
import { ConfigReadinessStatus } from "./ConfigReadinessStatus";

function renderConfiguredStatus() {
  server.use(
    http.get("*/api/v1/external-services/deepseek-credential", () =>
      HttpResponse.json({
        ...deepSeekCredentialFixture,
        credential_configured: true,
        published_revision: 1,
        loaded_revision: 1,
      }),
    ),
    http.get("*/api/v1/external-services/financial-credentials", () =>
      HttpResponse.json(financialCredentialsFixture.map((item) => ({ ...item, revision: 1 }))),
    ),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const status = (serviceReady: boolean) => (
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ConfigReadinessStatus serviceReady={serviceReady} />
      </MemoryRouter>
    </QueryClientProvider>
  );
  const view = render(status(true));
  return { client, setReady: (ready: boolean) => view.rerender(status(ready)) };
}

async function expectStatus(label: "配置待确认" | "配置状态未知" | "等待服务") {
  const trigger = await screen.findByRole("link", { name: label });

  expect(within(trigger).getByText(label)).toHaveClass("hidden", "sm:inline");
  expect(within(trigger).getByText("配置")).toHaveClass("sm:hidden");
  expect(trigger.querySelector("svg")).toHaveClass("lucide-circle-alert", "text-warning");
}

it("配置刷新失败时，桌面和窄屏都不再沿用凭据已保存的缓存，成功后恢复", async () => {
  const { client } = renderConfiguredStatus();
  await expectStatus("配置待确认");
  server.use(
    http.get("*/api/v1/external-services", () => HttpResponse.json({}, { status: 503 }), {
      once: true,
    }),
  );
  const refresh = () =>
    act(() => client.refetchQueries({ queryKey: ["external-services"], exact: true }));
  await refresh();
  await expectStatus("配置状态未知");
  await refresh();
  await expectStatus("配置待确认");
});

it("本地服务未就绪时，桌面和窄屏都撤下原有配置提示，连接恢复后重新显示", async () => {
  const { setReady } = renderConfiguredStatus();
  await expectStatus("配置待确认");
  setReady(false);
  await expectStatus("等待服务");
  setReady(true);
  await expectStatus("配置待确认");
});

it("只有发布版本和加载版本匹配时才显示生效", () => {
  expect(versionStatus(null, null)).toBe("状态待确认");
  expect(versionStatus(2, null)).toBe("已保存，待生效");
  expect(versionStatus(2, 1)).toBe("已保存，待生效");
  expect(versionStatus(2, 2)).toBe("已生效");
  expect(versionStatus(2, 3)).toBe("配置异常");
});
