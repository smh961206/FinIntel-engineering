import { isProblemError } from "../../api/client";
import { getSession } from "../../api/session";

class SessionChanged extends Error {}

// 只核对已登录的本机会话。不会请求系统口令，写入仍由服务端校验会话和版本。
export async function verifyCredentialSession(csrfToken: string, isCurrentSession: () => boolean) {
  const session = await getSession().catch(() => null);
  if (
    !session?.authenticated ||
    !csrfToken ||
    session.csrf_token !== csrfToken ||
    !isCurrentSession()
  ) {
    throw new SessionChanged();
  }
}

export function credentialFailure(error: unknown) {
  if (error instanceof SessionChanged)
    return "无法核实当前登录会话，未提交凭据。请重新核对登录状态。";
  if (isProblemError(error) && error.conflict) return "凭据版本冲突，请核对最新版本后重新打开。";
  return "未能确认凭据保存结果，请先核对最新版本。";
}
