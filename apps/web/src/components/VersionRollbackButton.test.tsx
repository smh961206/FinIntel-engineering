import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { VersionRollbackButton } from "./VersionRollbackButton";

it("回滚不可用时直接说明原因，退出确认后恢复按钮焦点并清空说明", async () => {
  const user = userEvent.setup();
  const client = new QueryClient();
  const props = { targetRevision: 1, effect: "保留已发布记录。", onRollback: vi.fn() };
  const { rerender } = render(
    <VersionRollbackButton {...props} disabled disabledReason="缺少发布基线" />,
    {
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    },
  );
  const trigger = screen.getByRole("button", { name: "回滚至此版本" });
  expect(trigger).toBeDisabled();
  expect(trigger).toHaveAccessibleDescription("缺少发布基线");
  expect(screen.getByText("缺少发布基线")).toBeVisible();
  rerender(<VersionRollbackButton {...props} />);
  await user.click(trigger);
  await user.type(screen.getByRole("textbox", { name: "人工确认说明" }), "暂不回滚");
  await user.keyboard("{Escape}");
  await waitFor(() => expect(trigger).toHaveFocus());
  await user.keyboard("{Enter}");
  expect(screen.getByRole("textbox", { name: "人工确认说明" })).toHaveValue("");
  expect(screen.getByRole("button", { name: "确认回滚" })).toBeDisabled();
  expect(props.onRollback).not.toHaveBeenCalled();
});
