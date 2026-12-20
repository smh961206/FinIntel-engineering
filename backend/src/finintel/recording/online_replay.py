"""在原始输入继续写入时从头重放，逐片核验后才衔接已公布前缀。"""

import csv
import os
import re
import shutil
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from .rolling import RollingIndex, SpoolTimelineError, sealed_digest, spool_bounds


class OnlineReplay:
    def __init__(self, index: RollingIndex):
        self.index = index
        self.folder = index.folder
        self.staging = self.folder / f".processor-replay-{uuid4().hex}"
        self.rejected = self.folder / f".processor-failed-{uuid4().hex}"
        self.staging.mkdir(mode=0o700)
        self.protected = {
            "spool": [
                (name, left, right, size, digest)
                for (name, left, right, size), digest in zip(
                    index.pieces, index.digests, strict=True
                )
            ]
            + [
                (f"spool-{i:06d}.ts", left, right, size, digest)
                for i, (left, right, size, digest) in enumerate(index.pending, len(index.pieces))
            ],
            "video": [
                (v.name, v.start_ms, v.end_ms, v.size, v.digest) for v in index.closed_videos
            ],
        }
        keep = {row[0] for entries in self.protected.values() for row in entries}
        # 重放失败、未追平或中途停录时，旧清单和对应原件必须仍在正式目录。
        # 按轨道先核对新前缀，再归档未发布旧文件。已发布文件永不移动。
        self.previous: dict[str, set[Path]] = {"spool": set(), "video": set()}
        self.minimum: dict[str, int] = {k: len(v) for k, v in self.protected.items()}
        for path in self.folder.iterdir():
            if path.name in keep:
                continue
            if path.name in ("video.csv", "spool.csv") or re.fullmatch(
                r"(?:video-\d{6}\.mkv|spool-\d{6}\.ts)", path.name
            ):
                if path.is_symlink() or not path.is_file():
                    raise SpoolTimelineError("派生重启路径非法")
                kind = path.name[:5]
                self.previous[kind].add(path)
                if path.suffix == ".csv":
                    if path.stat().st_size > 4 * 1024**2:
                        raise SpoolTimelineError("旧派生清单过大")
                    with path.open("rb") as old:
                        self.minimum[kind] = max(
                            self.minimum[kind], sum(line.endswith(b"\n") for line in old)
                        )
        self.rows: dict[str, list[list[str]]] = {"spool": [], "video": []}
        self.ends = {"spool": index.start_ms, "video": index.start_ms}

    def sync(self, *, final: bool = False) -> bool:
        for kind, extension in (("spool", "ts"), ("video", "mkv")):
            self._sync_kind(kind, extension, final=final)
        return not self.previous["spool"] and (
            not self.previous["video"] or self.minimum["video"] == 0
        )

    def close(self) -> None:
        # 此目录仅含可由原始输入重新生成的临时派生；硬链接已公布的文件保留
        # 于正式目录，原始输入及旧进程留下的原件完全不参与清理。
        shutil.rmtree(self.staging)

    def _sync_kind(self, kind: str, extension: str, *, final: bool) -> None:
        manifest = self.staging / f"{kind}.csv"
        old_rows = self.rows[kind]
        protected = self.protected[kind]
        if not manifest.exists():
            if final:
                raise SpoolTimelineError("重启派生缺少清单")
            return
        if manifest.is_symlink() or manifest.stat().st_size > 4 * 1024**2:
            raise SpoolTimelineError("重启派生清单非法")
        with manifest.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.reader(line for line in stream if line.endswith("\n")))
        if rows[: len(old_rows)] != old_rows:
            raise SpoolTimelineError("重启派生清单前缀改变")
        minimum = self.minimum[kind]
        if len(rows) < minimum or (
            not final and not (self.staging / f"{kind}-{minimum:06d}.{extension}").is_file()
        ):
            if final:
                raise SpoolTimelineError("重启派生短于旧清单")
            return
        accepted = list(old_rows)
        additions: list[tuple[Path, Path]] = []
        previous = self.ends[kind]
        for number, row in enumerate(rows[len(old_rows) :], len(old_rows)):
            name = f"{kind}-{number:06d}.{extension}"
            if len(row) != 3 or row[0] != name:
                raise SpoolTimelineError("重启派生清单编号不符")
            path = self.staging / name
            successor = self.staging / f"{kind}-{number + 1:06d}.{extension}"
            if not final and not successor.is_file():
                break
            if path.is_symlink() or not path.is_file():
                raise SpoolTimelineError("重启派生片不可用")
            left, right = spool_bounds(
                row[1],
                row[2],
                self.index.start_ms,
                previous if number else None,
                allow_gap=True,
                adjacent=(self.staging / f"{kind}-{number - 1:06d}.{extension}", path)
                if number
                else None,
            )
            canonical = self.folder / name
            if number < len(protected):
                _, expected_left, expected_right, expected_size, expected_digest = protected[number]
                if (
                    (left, right) != (expected_left, expected_right)
                    or canonical.stat().st_size != expected_size
                    or sealed_digest(canonical) != expected_digest
                ):
                    raise SpoolTimelineError("重启派生与已公布前缀不符")
                # MKV 容器 UID 可在重封装时变化；已登记 MKV 原件保持不变。
                # 其覆盖的已公布 TS 必须逐字节一致，再允许新的 TS 接续。
                if kind == "spool" and (
                    path.stat().st_size != expected_size or sealed_digest(path) != expected_digest
                ):
                    raise SpoolTimelineError("重启 TS 摘要不符")
            elif canonical in self.previous[kind]:
                additions.append((path, canonical))
            elif canonical.exists() or canonical.is_symlink():
                if canonical.is_symlink() or not canonical.samefile(path):
                    raise SpoolTimelineError("重启派生输出冲突")
            else:
                additions.append((path, canonical))
            accepted.append(row)
            previous = right
        if final and (not accepted or len(accepted) != len(rows) or len(accepted) < len(protected)):
            raise SpoolTimelineError("重启派生未覆盖已公布前缀")
        if len(accepted) < minimum or len(accepted) == len(old_rows):
            return
        # 只有经核验且已经关闭的文件进入正式清单，清单使用原子替换。
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.folder, delete=False) as temp:
            temporary = Path(temp.name)
            try:
                csv.writer(temp, lineterminator="\n").writerows(accepted)
                temp.flush()
                os.fsync(temp.fileno())
                if self.previous[kind]:
                    self.rejected.mkdir(mode=0o700, exist_ok=True)
                    if self.rejected.is_symlink():
                        raise SpoolTimelineError("旧派生备份目录非法")
                    for previous_path in self.previous[kind]:
                        os.link(previous_path, self.rejected / previous_path.name)
                for source, destination in additions:
                    if destination in self.previous[kind]:
                        # 先建链接再原子替换，磁盘不足也不能先删掉旧清单指向的片段。
                        incoming = self.staging / f".incoming-{destination.name}"
                        os.link(source, incoming)
                        os.replace(incoming, destination)
                    else:
                        os.link(source, destination)
                os.replace(temporary, self.folder / f"{kind}.csv")
                for stale in self.previous[kind].difference(dest for _, dest in additions):
                    if stale.suffix != ".csv":
                        stale.unlink()
                self.previous[kind].clear()
            finally:
                temporary.unlink(missing_ok=True)
        self.rows[kind] = accepted
        self.ends[kind] = previous
