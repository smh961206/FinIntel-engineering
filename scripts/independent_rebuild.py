"""独立重建的隔离子进程。仅接收本轮临时目录及外部摘要。"""

import json
import os
import sys
from pathlib import Path

from finintel.recording.independent import Seal, rebuild


def main() -> None:
    try:
        os.stat(sys.argv[1])
    except PermissionError:
        pass
    else:
        raise RuntimeError("原始媒体未被隔离")
    rebuild(Path.cwd() / "bundle", Seal(**json.load(sys.stdin)), Path.cwd() / "output")


if __name__ == "__main__":
    main()
