import type { RuntimeServiceValues } from "../../api/externalServices";
import { formatBeijingTime } from "../../lib/utils";

function describe(values: RuntimeServiceValues) {
  const tariff = values.tariff;
  const rows: Record<string, string | null | undefined> = {
    价格版本: values.price_version,
    "每小时价格（元）": values.rate_per_hour,
    音频预处理:
      values.preprocessing === "gain-v1"
        ? "增强偏小的声音"
        : values.preprocessing
          ? "保留原音量"
          : null,
  };
  if (values.rate_per_hour) return rows;
  rows["计价方式"] = tariff ? "分时与缓存价目" : "固定上限价";
  if (!tariff) {
    rows["百万输入 Token"] = values.input_per_million;
    rows["百万输出 Token"] = values.output_per_million;
    return rows;
  }
  rows["生效时间"] = Number.isFinite(Date.parse(tariff.effective_from))
    ? formatBeijingTime(tariff.effective_from)
    : "待填写";
  rows["高峰工作日"] = tariff.peak_weekdays.join("、");
  rows["高峰时段"] = tariff.peak_windows.map((w) => w.start + "–" + w.end).join("、");
  rows["法定节假日"] = tariff.public_holidays.join("、") || "无";
  for (const [label, price] of [
    ["高峰", tariff.peak],
    ["空闲", tariff.off_peak],
  ] as const) {
    rows[label + "命中输入价"] = price.cache_hit_input_per_million;
    rows[label + "未命中输入价"] = price.cache_miss_input_per_million;
    rows[label + "输出价"] = price.output_per_million;
  }
  return rows;
}

export function runtimeChanges(initial: RuntimeServiceValues, next: RuntimeServiceValues) {
  const before = describe(initial);
  const after = describe(next);
  return [...new Set([...Object.keys(before), ...Object.keys(after)])]
    .filter((field) => before[field] !== after[field])
    .map((field) => ({ field, from: before[field] || "未设置", to: after[field] || "未设置" }));
}
