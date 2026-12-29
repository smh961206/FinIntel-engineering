import { CircleGauge, Plug, Wallet } from "lucide-react";

export const settingsSections = [
  {
    key: "status",
    keywords: "配置检查 缺少密钥 系统概况 后台加载",
    title: "配置状态",
    icon: CircleGauge,
    description: "核对服务配置、受影响的功能和后台加载版本。",
  },
  {
    key: "providers",
    keywords: "API Key 服务管理 供应商 轮换 运行配置",
    title: "密钥与服务",
    icon: Plug,
    description: "管理供应商凭据、数据来源和服务参数。场景模型在提示词工程中设置。",
  },
  {
    key: "billing",
    keywords: "账单 花费 多少钱 对账",
    title: "用量与费用",
    icon: Wallet,
    description: "核对已结算费用，按调用记录追查来源和计价依据。",
  },
] as const;

// 只恢复已登记的服务定位。地址中不携带凭据、表单值或外部链接。
const serviceTargets = [
  "deepseek",
  "deepseek.asr",
  "deepseek.flash",
  "deepseek.pro",
  "hithink",
  "tushare",
  "longbridge",
] as const;
export type ServiceTarget = (typeof serviceTargets)[number];

export function readServiceTarget(params: URLSearchParams) {
  return params.size === 1
    ? serviceTargets.find((name) => name === params.get("service"))
    : undefined;
}
