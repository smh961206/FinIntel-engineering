from __future__ import annotations

import unittest
from pathlib import Path


class StaticSecurityTests(unittest.TestCase):
    def test_no_shell_or_tls_bypass_or_browser_sandbox_disable(self) -> None:
        root = Path(__file__).resolve().parents[1] / "finintel_poc03"
        combined = "\n".join(path.read_text(encoding="utf-8") for path in root.glob("*.py"))
        forbidden = (
            "shell=True",
            "check_hostname=False",
            "CERT_NONE",
            "--no-sandbox",
        )
        for token in forbidden:
            with self.subTest(token=token):
                self.assertNotIn(token, combined)

    def test_no_platform_write_operations(self) -> None:
        root = Path(__file__).resolve().parents[1] / "finintel_poc03"
        combined = "\n".join(path.read_text(encoding="utf-8").lower() for path in root.glob("*.py"))
        for operation in ("follow_creator", "post_comment", "like_video", "send_message"):
            self.assertNotIn(operation, combined)

    def test_network_harness_has_no_direct_ffmpeg_or_shell_transport(self) -> None:
        root = Path(__file__).resolve().parents[1] / "finintel_poc03"
        combined = "\n".join(
            (root / name).read_text(encoding="utf-8").lower()
            for name in ("stage_b.py", "budget_guard.py")
        )
        for token in ("ffmpeg", "subprocess", "os.system", "popen"):
            with self.subTest(token=token):
                self.assertNotIn(token, combined)


if __name__ == "__main__":
    unittest.main()
