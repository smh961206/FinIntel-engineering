export function offset(ms: number, precise = false) {
  if (!Number.isFinite(ms) || ms < 0) return "时间未知";
  const seconds = Math.floor(ms / 1000);
  const label = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
    .map((value) => String(value).padStart(2, "0"))
    .join(":");
  return precise && ms % 1000 !== 0 ? label + "." + String(ms % 1000).padStart(3, "0") : label;
}
