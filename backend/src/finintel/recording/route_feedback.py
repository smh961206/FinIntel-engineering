"""同场续录线路反馈。只把主机摘要和固定分类写入运行记录。"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

from .candidates import _expiry

FAILURE_TTL = timedelta(seconds=30)
HANDOFF_TTL = timedelta(seconds=15)


@dataclass(frozen=True, slots=True)
class FlvHandoff:
    """HLS 预警时取得的一条已经核验的官方 FLV，仅供下一次同场运行。"""

    run_id: UUID
    identity: str = field(repr=False)
    created: datetime
    source: str
    url: str = field(repr=False)

    def current(self, run_id: UUID, identity: str, now: datetime) -> bool:
        if self.run_id != run_id or self.identity != identity:
            return False
        expiry = _expiry(self.url)
        return timedelta(0) <= now - self.created < HANDOFF_TTL and (not expiry or expiry > now)


def recent_failures(info: dict[str, object], now: datetime) -> dict[str, datetime]:
    """历史运行可能只有总次数，不能推测失败主机。"""
    failures = info.get("route_failed_at")
    if not isinstance(failures, dict):
        return {}
    recent = {}
    for host, timestamp in failures.items():
        if not isinstance(host, str) or len(host) != 64 or not isinstance(timestamp, str):
            continue
        try:
            failed_at = datetime.fromisoformat(timestamp)
        except ValueError:
            continue
        if failed_at.tzinfo and timedelta(0) <= now - failed_at < FAILURE_TTL:
            recent[host] = failed_at.astimezone(UTC)
    return recent
