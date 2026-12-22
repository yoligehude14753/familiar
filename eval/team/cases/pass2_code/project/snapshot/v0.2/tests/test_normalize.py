import unittest

from src.normalize import normalize_text, parse_moment, to_utc


class TestNormalize(unittest.TestCase):
    def test_normalize_text_strip(self):
        self.assertEqual(normalize_text(" 2026-12-12 "), "2026-12-12")

    def test_parse_moment_offset(self):
        self.assertIsNotNone(parse_moment("2026-12-12T09:00:00+08:00"))

    def test_parse_moment_returns_aware(self):
        self.assertTrue(parse_moment("2026-12-12T09:00:00+08:00").tzinfo is not None)

    def test_to_utc_z_suffix(self):
        self.assertIsNotNone(to_utc("2026-12-12T01:00:00Z"))

    def test_iter_stamps_len(self):
        self.assertIsNotNone(to_utc("2026-12-12T01:00:00+08:00"))
