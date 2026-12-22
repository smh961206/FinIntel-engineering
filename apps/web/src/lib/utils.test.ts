import { expect, it, vi } from "vitest";

import { formatMoney, newIdempotencyKey } from "./utils";

it("局域网 HTTP 缺少 randomUUID 时仍能生成独立的 UUID v4", () => {
  vi.stubGlobal("crypto", { getRandomValues: crypto.getRandomValues.bind(crypto) });
  try {
    expect(newIdempotencyKey()).toMatch(
      /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/,
    );
    expect(newIdempotencyKey()).not.toBe(newIdempotencyKey());
  } finally {
    vi.unstubAllGlobals();
  }
});

it("金额保留有效小数并按币种格式化", () => {
  expect(formatMoney("0.00", "CNY")).toBe("¥0.00");
  expect(formatMoney("1.10875070", "CNY")).toBe("¥1.1087507");
  expect(formatMoney("10817.20450", "CNY")).toBe("¥10,817.2045");
  expect(formatMoney("0.00000001", "CNY")).toBe("¥0.00000001");
  expect(formatMoney("1.20000000", "USD")).toBe("1.20 USD");
});
