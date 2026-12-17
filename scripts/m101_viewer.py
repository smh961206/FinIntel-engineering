"""编译固定的 macOS 合成窗口，不接受 URL、文件或外部页面参数。"""

import argparse
import base64
import subprocess
import tempfile
from pathlib import Path

from m101_manual_window import HTML, exclusive


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--focus-test", action="store_true")
    args = parser.parse_args()
    flags = ["-DSELF_TEST"] if args.self_test or args.focus_test else []
    if args.focus_test:
        flags.append("-DFOCUS_TEST")
    source = Path(__file__).resolve().with_suffix(".swift")
    with exclusive() as lock_fd, tempfile.TemporaryDirectory(prefix="m101-viewer-") as temp:
        fixture = Path(temp) / "Fixture.swift"
        encoded = base64.b64encode(HTML.encode()).decode()
        fixture.write_text(
            'import Foundation\nlet fixtureHTML = String(decoding: Data(base64Encoded: "'
            + encoded
            + '")!, as: UTF8.self)\n'
        )
        binary = Path(temp) / "viewer"
        subprocess.run(
            ["/usr/bin/swiftc", "-parse-as-library", *flags, source, fixture, "-o", binary],
            check=True,
        )
        return subprocess.run(
            [binary], pass_fds=(lock_fd,), check=False, timeout=20 if flags else 310
        ).returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BlockingIOError:
        raise SystemExit("已有演练窗口") from None
