import { expect, it, vi } from "vitest";

import { formatUsage } from "./usage";
import { formatBeijingTime, formatMoney, newIdempotencyKey } from "./utils";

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

it("按十进制进位并区分微额、零值和非金额", () => {
  expect(formatMoney("0.00", "CNY")).toBe("¥0.00");
  expect(formatMoney("1.10875070", "CNY")).toBe("¥1.11");
  expect(formatMoney("9007199254740999.995", "CNY")).toBe("¥9,007,199,254,741,000.00");
  expect(formatMoney("0.09995", "CNY")).toBe("¥0.10");
  expect(formatMoney("0.00009999", "CNY")).toBe("<¥0.0001");
  expect(formatMoney("-0.00000001", "CNY")).toBe(">¥-0.0001");
  expect(formatMoney("-0.00000000", "CNY")).toBe("¥0.00");
  expect(formatMoney("0.00000001", "CNY", "exact")).toBe("¥0.00000001");
  expect(formatMoney("10817.20450", "CNY", "exact")).toBe("¥10,817.2045");
  expect(formatMoney("1.20000000", "USD")).toBe("1.20 USD");
  expect(formatMoney("未知", "USD")).toBe("未知 USD");
});
it("北京时间按分钟显示，精确值保留秒，音频进位不出现 60 秒", () => {
  const time = "2026-12-31T16:03:59Z";
  expect(formatBeijingTime(time)).toBe("2027/01/01 00:03");
  expect(formatBeijingTime(time, "exact")).toBe("2027/01/01 00:03:59");
  expect(formatUsage(0, "0.001")).toBe("音频 <0.1 秒");
  expect(formatUsage(0, "3599.999")).toBe("音频 1 小时");
  expect(formatUsage(0, "3599.999", "exact")).toBe("音频 59 分 59.999 秒");
});
