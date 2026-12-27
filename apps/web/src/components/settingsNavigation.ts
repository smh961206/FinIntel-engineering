import { CircleGauge, Plug, Wallet } from "lucide-react";

export const settingsSections = [
  {
    key: "status",
    keywords: "配置检查 缺少密钥",
    title: "配置状态",
    icon: CircleGauge,
    description: "查看密钥是否齐全。配置未齐时，录制和已有内容仍可使用。",
  },
  {
    key: "providers",
    keywords: "API Key 服务管理 供应商 轮换 运行配置",
    title: "密钥与服务",
    icon: Plug,
    description: "统一配置外部服务密钥，并查看接口、计费和运行配置。",
  },
  {
    key: "billing",
    keywords: "账单 花费 多少钱 对账",
    title: "用量与费用",
    icon: Wallet,
    description: "查看真实服务的用量、费用和调用记录。",
  },
] as const;
