export function recall(key: string, fallback: number, allowed?: number[]) {
  try {
    const raw = localStorage.getItem("finintel.live." + key);
    const value = Number(raw);
    if (raw && Number.isFinite(value) && (!allowed || allowed.includes(value))) return value;
  } catch {
    /* 隐私模式下仍可播放。 */
  }
  return fallback;
}

export function remember(key: string, value: number | null) {
  try {
    if (value === null) localStorage.removeItem("finintel.live." + key);
    else localStorage.setItem("finintel.live." + key, String(value));
  } catch {
    /* 存储不可用时仅保留本次设置。 */
  }
}

// 只有用户主动操作才写入；不存在表示尚未选择，由播放器按场景给默认值。
export function recallMutedChoice(): boolean | null {
  const value = recall("muted", -1, [0, 1]);
  return value === -1 ? null : value === 1;
}

export function rememberMutedChoice(value: boolean) {
  remember("muted", value ? 1 : 0);
}

// 沿用旧版轨道编号。原稿、对照与校对稿均视为开启，只有 3 表示关闭。
const subtitlesOff = 3;

export function recallSubtitles() {
  return recall("subtitle.track", 0) !== subtitlesOff;
}

export function rememberSubtitles(enabled: boolean) {
  remember("subtitle.track", enabled ? 0 : subtitlesOff);
}
