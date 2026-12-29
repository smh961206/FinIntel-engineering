import {
  Activity,
  CircleGauge,
  HardDrive,
  Plug,
  ScanLine,
  ShieldCheck,
  SlidersHorizontal,
  Wallet,
} from "lucide-react";

export const settingsSections = [
  {
    group: "常用",
    key: "status",
    title: "系统概况",
    icon: CircleGauge,
    keywords: "配置状态 配置检查 缺少密钥 后台加载 待处理",
    description: "查看运行状态，直接修改常用设置。",
  },
  {
    group: "接入与配置",
    key: "providers",
    title: "密钥与服务",
    icon: Plug,
    keywords: "API Key 服务管理 供应商 轮换 数据源",
    description: "管理供应商密钥和财经数据来源。",
  },
  {
    group: "接入与配置",
    key: "runtime",
    title: "运行配置",
    icon: SlidersHorizontal,
    keywords: "参数 策略 版本 发布 回退 加载 计价",
    description: "调整服务参数，核对发布和加载版本。",
  },
  {
    group: "接入与配置",
    key: "platforms",
    title: "平台授权",
    icon: ScanLine,
    keywords: "登录 扫码 抖音 B站 访问身份 限流 轮询",
    description: "管理抖音和 B 站访问身份，查看监控受影响的范围。",
  },
  {
    group: "运行与数据",
    key: "health",
    title: "运行健康",
    icon: Activity,
    keywords: "巡检 服务状态 异常 诊断 自检",
    description: "检查本机服务和业务异常。",
  },
  {
    group: "运行与数据",
    key: "billing",
    title: "用量与费用",
    icon: Wallet,
    keywords: "账单 花费 多少钱 对账 待核实 调用明细",
    description: "查看费用变化，追溯每次调用。",
  },
  {
    group: "运行与数据",
    key: "storage",
    title: "存储与备份",
    icon: HardDrive,
    keywords: "磁盘 录制盘 空间 清理 恢复",
    description: "核对磁盘空间、媒体占用和备份记录。",
  },
  {
    group: "运行与数据",
    key: "security",
    title: "安全与设备",
    icon: ShieldCheck,
    keywords: "登录 会话 退出 设备 访问 审计",
    description: "查看当前登录、其他会话和访问范围。",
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
