import { expect, it, vi } from "vitest";

import { newIdempotencyKey } from "./utils";

it("局域网 HTTP 缺少 randomUUID 时仍能生成独立的 UUID v4", () => {
  vi.stubGlobal("crypto", { getRandomValues: crypto.getRandomValues.bind(crypto) });
  try {
    const key = newIdempotencyKey();
    expect(key).toMatch(/^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/);
    expect(newIdempotencyKey()).not.toBe(key);
  } finally {
    vi.unstubAllGlobals();
  }
});
