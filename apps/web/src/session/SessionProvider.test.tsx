import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";

import { recheckCredential } from "../api/credentials";
import * as sessionApi from "../api/session";
import { sessionFixture } from "../test/fixtures";
import { server } from "../test/server";
import { SessionProvider, useSession } from "./SessionProvider";

const signedOut = { authenticated: false, password_required: true, csrf_token: "pre-auth" };
const cacheKey = ["workspace"];

async function openWorkspace() {
  const client = new QueryClient();
  const user = userEvent.setup();
  let check: Promise<boolean>;
  function Workspace() {
    const { logout, recoverAfterStreamInterruption, csrfToken, errorMessage } = useSession();
    return (
      <>
        <input aria-label="草稿" />
        <span>{csrfToken}</span>
        <button
          onClick={() => {
            check = recoverAfterStreamInterruption();
          }}
        >
          检查会话
        </button>
        <button onClick={() => void logout().catch(() => undefined)}>注销</button>
        {errorMessage && <p role="alert">{errorMessage}</p>}
      </>
    );
  }
  const { unmount } = render(
    <QueryClientProvider client={client}>
      <SessionProvider>
        <Workspace />
      </SessionProvider>
    </QueryClientProvider>,
  );
  await screen.findByText(sessionFixture.csrf_token);
  client.setQueryData(cacheKey, "原会话");
  return { client, user, unmount, waitForCheck: () => check };
}

function deferSessionCheck(result: sessionApi.Session) {
  let release: () => void = () => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const response = gate.then(() => result);
  vi.spyOn(sessionApi, "getSession").mockReturnValueOnce(response);
  return async () => {
    release();
    await response;
  };
}

function rejectWrite() {
  const requests = vi.fn(() => HttpResponse.json({ code: "CSRF_REJECTED" }, { status: 403 }));
  server.use(http.post("*/api/v1/credentials/bilibili/recheck", requests));
  return requests;
}

async function deferWriteProblem(status: 401 | 403) {
  const code = status === 401 ? "AUTHENTICATION_REQUIRED" : "CSRF_REJECTED";
  let release: () => void = () => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const write = vi.fn(async () => {
    await gate;
    return HttpResponse.json({ code }, { status });
  });
  server.use(http.post("*/api/v1/credentials/bilibili/recheck", write));
  const result = recheckCredential("bilibili", sessionFixture.csrf_token);
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1));
  return async () => {
    await act(async () => {
      release();
      await expect(result).rejects.toMatchObject({ status, problem: { code } });
    });
    expect(write).toHaveBeenCalledTimes(1);
  };
}

async function submitWrite() {
  await act(async () => {
    await expect(recheckCredential("bilibili", sessionFixture.csrf_token)).rejects.toMatchObject({
      status: 403,
    });
  });
}

describe("工作区会话恢复", () => {
  it.each([401, 403] as const)("注销后迟到的 %i 不会重新申请本机会话", async (status) => {
    const { user } = await openWorkspace();
    const finish = await deferWriteProblem(status);
    server.use(http.post("*/api/v1/session/logout", () => new HttpResponse(null, { status: 204 })));
    await user.click(screen.getByText("注销"));
    await screen.findByText("已安全注销");
    const check = vi.spyOn(sessionApi, "getSession");
    await finish();
    expect(check).not.toHaveBeenCalled();
    expect(screen.getByText("已安全注销")).toBeVisible();
  });

  it.each([401, 403] as const)("重新登录后忽略旧请求的 %i，保留新输入和缓存", async (status) => {
    const { client, user } = await openWorkspace();
    const finish = await deferWriteProblem(status);
    server.use(
      http.post("*/api/v1/session/logout", () => new HttpResponse(null, { status: 204 })),
      http.get("*/api/v1/session", () => HttpResponse.json(signedOut)),
      http.post("*/api/v1/session/login", () =>
        HttpResponse.json({ ...sessionFixture, csrf_token: "new-login" }),
      ),
    );
    await user.click(screen.getByText("注销"));
    await user.click(await screen.findByText("重新连接"));
    await user.type(await screen.findByLabelText("本地密码"), "fixture");
    await user.click(screen.getByText("进入 FinIntel"));
    await screen.findByText("new-login");
    await user.type(screen.getByLabelText("草稿"), "新输入");
    client.setQueryData(cacheKey, "新会话");
    const check = vi.spyOn(sessionApi, "getSession");
    await finish();
    expect(check).not.toHaveBeenCalled();
    expect(screen.getByText("new-login")).toBeVisible();
    expect(screen.getByLabelText("草稿")).toHaveValue("新输入");
    expect(client.getQueryData(cacheKey)).toBe("新会话");
  });

  it("卸载后迟到的 401 不交给新挂载的工作区", async () => {
    const first = await openWorkspace();
    const finish = await deferWriteProblem(401);
    first.unmount();
    const next = await openWorkspace();
    const check = vi.spyOn(sessionApi, "getSession");
    await finish();
    expect(check).not.toHaveBeenCalled();
    expect(next.client.getQueryData(cacheKey)).toBe("原会话");
  });

  it("仅刷新 CSRF 令牌后，在途请求返回的同会话 401 仍触发失权处理", async () => {
    const { client } = await openWorkspace();
    const finish = await deferWriteProblem(401);
    rejectWrite();
    server.use(
      http.get("*/api/v1/session", () =>
        HttpResponse.json({ ...sessionFixture, csrf_token: "fresh" }),
      ),
    );
    await submitWrite();
    await screen.findByText("fresh");
    server.use(http.get("*/api/v1/session", () => HttpResponse.json(signedOut)));
    await finish();
    await screen.findByLabelText("本地密码");
    expect(client.getQueryData(cacheKey)).toBeUndefined();
  });

  it("注销后迟到的实时连接检查不能重新打开工作区", async () => {
    const { client, user, waitForCheck } = await openWorkspace();
    const release = deferSessionCheck(sessionFixture);
    server.use(http.post("*/api/v1/session/logout", () => new HttpResponse(null, { status: 204 })));
    await user.click(screen.getByText("检查会话"));
    await user.click(screen.getByText("注销"));
    await screen.findByText("已安全注销");
    await act(async () => {
      await release();
      expect(await waitForCheck()).toBe(false);
    });
    expect(screen.getByText("已安全注销")).toBeVisible();
    expect(screen.queryByLabelText("草稿")).toBeNull();
    expect(client.getQueryData(cacheKey)).toBeUndefined();
  });

  it("失权后重新登录，旧检查不能清除较新会话和缓存", async () => {
    const { client, user, waitForCheck } = await openWorkspace();
    const release = deferSessionCheck(signedOut);
    await user.click(screen.getByText("检查会话"));
    server.use(
      http.get("*/api/v1/health", () => HttpResponse.json({}, { status: 401 })),
      http.get("*/api/v1/session", () => HttpResponse.json(signedOut)),
      http.post("*/api/v1/session/login", () =>
        HttpResponse.json({ ...sessionFixture, csrf_token: "new-login" }),
      ),
    );
    await act(async () => {
      await expect(sessionApi.getHealth()).rejects.toMatchObject({ status: 401 });
    });
    await user.type(await screen.findByLabelText("本地密码"), "fixture");
    expect(client.getQueryData(cacheKey)).toBeUndefined();
    await user.click(screen.getByText("进入 FinIntel"));
    await screen.findByText("new-login");
    client.setQueryData(cacheKey, "新会话");
    await act(async () => {
      await release();
      expect(await waitForCheck()).toBe(true);
    });
    expect(screen.getByText("new-login")).toBeVisible();
    expect(client.getQueryData(cacheKey)).toBe("新会话");
  });

  it("CSRF 刷新确认失权时清除缓存并退出工作区", async () => {
    const { client } = await openWorkspace();
    const requests = rejectWrite();
    server.use(http.get("*/api/v1/session", () => HttpResponse.json(signedOut)));
    await submitWrite();
    await screen.findByLabelText("本地密码");
    expect(screen.queryByLabelText("草稿")).toBeNull();
    expect(client.getQueryData(cacheKey)).toBeUndefined();
    expect(requests).toHaveBeenCalledTimes(1);
  });

  it("401 优先于在途的 CSRF 刷新，迟到的令牌不能恢复工作区", async () => {
    const { client } = await openWorkspace();
    const release = deferSessionCheck(sessionFixture);
    rejectWrite();
    await submitWrite();
    server.use(
      http.get("*/api/v1/health", () => HttpResponse.json({}, { status: 401 })),
      http.get("*/api/v1/session", () => HttpResponse.json(signedOut)),
    );
    await act(async () => {
      await expect(sessionApi.getHealth()).rejects.toMatchObject({ status: 401 });
    });
    await screen.findByLabelText("本地密码");
    await act(release);
    expect(screen.queryByLabelText("草稿")).toBeNull();
    expect(client.getQueryData(cacheKey)).toBeUndefined();
  });

  it("注销未确认且服务端仍认可当前会话时保留输入和缓存", async () => {
    const { client, user } = await openWorkspace();
    server.use(http.post("*/api/v1/session/logout", () => HttpResponse.json({}, { status: 503 })));
    await user.type(screen.getByLabelText("草稿"), "保留输入");
    await user.click(screen.getByText("注销"));
    expect(await screen.findByRole("alert")).toHaveTextContent("注销未被服务端确认");
    expect(screen.getByLabelText("草稿")).toHaveValue("保留输入");
    expect(client.getQueryData(cacheKey)).toBe("原会话");
  });

  it("注销收到 401 又无法核验时不再展示失权内容，也不谎报注销成功", async () => {
    const { client, user } = await openWorkspace();
    server.use(
      http.post("*/api/v1/session/logout", () => HttpResponse.json({}, { status: 401 })),
      http.get("*/api/v1/session", () => HttpResponse.json({}, { status: 503 })),
    );
    await user.click(screen.getByText("注销"));
    await screen.findByText("本地服务不可用");
    expect(screen.queryByLabelText("草稿")).toBeNull();
    expect(screen.queryByText("已安全注销")).toBeNull();
    expect(client.getQueryData(cacheKey)).toBeUndefined();
  });

  it("正常刷新 CSRF 时保留输入和缓存，不重放写请求", async () => {
    const { client, user } = await openWorkspace();
    const requests = rejectWrite();
    server.use(
      http.get("*/api/v1/session", () =>
        HttpResponse.json({ ...sessionFixture, csrf_token: "fresh" }),
      ),
    );
    await user.type(screen.getByLabelText("草稿"), "保留输入");
    await submitWrite();
    await screen.findByText("fresh");
    expect(screen.getByLabelText("草稿")).toHaveValue("保留输入");
    expect(client.getQueryData(cacheKey)).toBe("原会话");
    expect(requests).toHaveBeenCalledTimes(1);
  });
});
