const intentionalExits = new WeakMap<HTMLVideoElement, number>();
const intentTtlMs = 2_000;

// 代码主动关闭或切换画中画时，退出事件不能误判成用户点击“返回标签页”。
export function markIntentionalPictureInPictureExit(video: HTMLVideoElement) {
  intentionalExits.set(video, Date.now() + intentTtlMs);
}

export function takeIntentionalPictureInPictureExit(video: HTMLVideoElement): boolean {
  const expiry = intentionalExits.get(video);
  if (expiry === undefined) return false;
  intentionalExits.delete(video);
  return Date.now() <= expiry;
}
