import type { Account } from "../api/creators";

export const platform = { bilibili: "B站", douyin: "抖音" };
export const root = ["creators"] as const;
export const publicationMonitorNotice = "已保存设置，尚未启用采集";

export function roomBase(kind: keyof typeof platform) {
  return kind === "douyin" ? "https://live.douyin.com/" : "https://live.bilibili.com/";
}

export function roomNumberFor(account: Account) {
  return account.platform === "douyin" ? account.web_rid : account.room_id;
}

export function validProfileUrl(target: keyof typeof platform, url: string) {
  const value = url.trim();
  if (value.length > 512 || /[\s\\]/.test(value)) return false;
  const [link = ""] = value.split(/[?#]/, 1);
  return target === "bilibili"
    ? /^https:\/\/(?:space\.bilibili\.com\/[1-9][0-9]*|m\.bilibili\.com\/space\/[1-9][0-9]*|b23\.tv\/[A-Za-z0-9_-]+)\/?$/.test(
        link,
      )
    : /^https:\/\/(?:(?:(?:www|m)\.)?douyin\.com\/user\/[A-Za-z0-9_-]+|v\.douyin\.com\/[A-Za-z0-9_-]+)\/?$/.test(
        link,
      );
}

export function roomErrorMessage(account: Account, canManage: boolean) {
  const site = platform[account.platform];
  switch (account.room_error_code) {
    case "NETWORK_UNKNOWN":
      return `暂时无法读取${site}核验信息，请稍后重试。`;
    case "ROOM_UNKNOWN":
      return roomNumberFor(account)
        ? "未能确认直播间，请检查房间号后重试。"
        : canManage
          ? "未获取到可核验的直播间号，可点击铅笔手动填写。"
          : "未获取到可核验的直播间号。";
    case "WAITING_AUTH":
      return `请先检查${site}授权，再核验直播间。`;
    case "TARGET_MISMATCH":
      return "直播间与当前账号不匹配，请核对房间号。";
    default:
      return "暂时无法确认直播间，请稍后重试。";
  }
}

export function accountIdentifier(account: Account) {
  if (account.platform === "bilibili") return { label: "UID", value: account.external_id };
  const handle = account.douyin_handle?.trim();
  if (handle) return { label: "抖音号", value: handle };
  return account.platform_user_id ? { label: "UID", value: account.platform_user_id } : null;
}
