import { render, screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../App";
import { server } from "../test/server";

it.each([
  ["tasks", "任务列表", "搜索任务"],
  ["creators", "博主列表", "搜索博主"],
])("空列表也在筛选栏前展示图标和标题 · %s", async (path, title, search) => {
  server.use(
    http.get(`*/api/v1/${path}`, () =>
      HttpResponse.json({ items: [], accounts: [], total_count: 0, next_cursor: null }),
    ),
  );
  window.history.replaceState({}, "", "/" + path);
  render(<App />);
  const panel = within(await screen.findByRole("region", { name: title }));
  const heading =
    path === "tasks"
      ? screen.getByRole("heading", { name: "任务中心", level: 1 })
      : panel.getByRole("heading", { name: title, level: 2 });
  if (path === "tasks") expect(panel.queryByRole("heading", { name: title })).toBeNull();
  expect(heading).toBeVisible();
  expect(heading.querySelector('svg[aria-hidden="true"]')).toHaveClass("text-accent");
  expect(heading.compareDocumentPosition(panel.getByLabelText(search))).toBe(
    Node.DOCUMENT_POSITION_FOLLOWING,
  );
});
