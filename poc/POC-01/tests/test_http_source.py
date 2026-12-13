from __future__ import annotations

import unittest

from finintel_poc01.http_source import parse_byte_range


class ByteRangeTests(unittest.TestCase):
    def test_closed_range(self) -> None:
        self.assertEqual(parse_byte_range("bytes=0-1023", 2048), (0, 1023))

    def test_open_range(self) -> None:
        self.assertEqual(parse_byte_range("bytes=1000-", 2048), (1000, 2047))

    def test_suffix_range(self) -> None:
        self.assertEqual(parse_byte_range("bytes=-100", 2048), (1948, 2047))

    def test_invalid_or_multi_range(self) -> None:
        self.assertIsNone(parse_byte_range("bytes=2048-", 2048))
        self.assertIsNone(parse_byte_range("bytes=0-1,4-5", 2048))
        self.assertIsNone(parse_byte_range("items=0-1", 2048))


if __name__ == "__main__":
    unittest.main()
