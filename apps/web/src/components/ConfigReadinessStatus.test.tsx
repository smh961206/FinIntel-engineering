import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { MemoryRouter } from "react-router-dom";
import { expect, it } from "vitest";

import { deepSeekCredentialFixture, financialCredentialsFixture } from "../test/fixtures";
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

async function expectStatus(label: "配置齐全" | "配置状态未知" | "等待服务") {
  const trigger = await screen.findByRole("link", { name: label });
  const ready = label === "配置齐全";
  expect(within(trigger).getByText(label)).toHaveClass("hidden", "sm:inline");
  expect(within(trigger).getByText(ready ? "齐全" : "配置")).toHaveClass("sm:hidden");
  expect(trigger.querySelector("svg")).toHaveClass(
    ready ? "lucide-circle-check" : "lucide-circle-alert",
    ready ? "text-success" : "text-warning",
  );
}

it("配置刷新失败时，桌面和窄屏都不再沿用已齐全的缓存，成功后恢复", async () => {
  const { client } = renderConfiguredStatus();
  await expectStatus("配置齐全");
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
  await expectStatus("配置齐全");
});

it("本地服务未就绪时，桌面和窄屏都撤下配置齐全提示，连接恢复后重新显示", async () => {
  const { setReady } = renderConfiguredStatus();
  await expectStatus("配置齐全");
  setReady(false);
  await expectStatus("等待服务");
  setReady(true);
  await expectStatus("配置齐全");
});
