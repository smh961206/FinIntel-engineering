from __future__ import annotations

import unittest

from finintel_poc01.models import percentile


class PercentileTests(unittest.TestCase):
    def test_known_quantiles(self) -> None:
        values = [0.0, 10.0, 20.0, 30.0, 40.0]
        self.assertEqual(percentile(values, 0.5), 20.0)
        self.assertEqual(percentile(values, 0.95), 38.0)

    def test_empty(self) -> None:
        self.assertEqual(percentile([], 0.95), 0.0)


if __name__ == "__main__":
    unittest.main()
