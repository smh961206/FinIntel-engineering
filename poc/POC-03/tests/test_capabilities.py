from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from finintel_poc03.capabilities import (
    build_platform_matrix,
    load_matrix,
    matrix_summary,
    write_platform_matrices,
)
from finintel_poc03.models import MatrixStatus, Platform


class CapabilityMatrixTests(unittest.TestCase):
    def test_platform_matrices_do_not_claim_real_capabilities(self) -> None:
        for platform in Platform:
            matrix = build_platform_matrix(platform)
            self.assertTrue(matrix.rows)
            real_rows = [
                row
                for row in matrix.rows
                if row.authorization_reference != "NO_REAL_CREDENTIAL_USED"
            ]
            self.assertTrue(real_rows)
            self.assertTrue(
                all(row.status != MatrixStatus.PASS for row in real_rows),
                platform,
            )
            summary = matrix_summary(matrix)
            self.assertGreater(summary[MatrixStatus.BLOCKED.value], 0)

    def test_independent_matrices_round_trip(self) -> None:
        with tempfile.TemporaryDirectory(prefix="poc03-matrix-") as temporary:
            paths = write_platform_matrices(Path(temporary))
            self.assertEqual(set(paths), {"bilibili", "douyin"})
            bili = load_matrix(paths["bilibili"])
            douyin = load_matrix(paths["douyin"])
            self.assertEqual(bili.platform, Platform.BILIBILI)
            self.assertEqual(douyin.platform, Platform.DOUYIN)
            self.assertNotEqual(
                [row.capability for row in bili.rows],
                [row.capability for row in douyin.rows],
            )


if __name__ == "__main__":
    unittest.main()
