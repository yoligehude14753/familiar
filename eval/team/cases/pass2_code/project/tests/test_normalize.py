import unittest
import datetime as dt

from src.normalize import iter_stamps, normalize_text, parse_moment, to_utc


class TestNormalize(unittest.TestCase):
    def test_normalize_text_fullwidth_space(self):
        self.assertEqual(normalize_text("\u3000 2026-12-12 "), "2026-12-12")

    def test_normalize_text_zero_width(self):
        self.assertEqual(normalize_text("\u200b2026-12-12\u200b"), "2026-12-12")

    def test_normalize_text_bom(self):
        self.assertEqual(normalize_text("\ufeff2026-12-12"), "2026-12-12")

    def test_parse_moment_offset(self):
        got = parse_moment("2026-12-12T09:00:00+08:00")
        self.assertEqual(got.utcoffset(), dt.timedelta(hours=8))

    def test_parse_moment_z_suffix(self):
        got = to_utc("2026-12-12T01:00:00Z")
        self.assertEqual(got, dt.datetime(2026, 12, 12, 1, 0, tzinfo=dt.timezone.utc))

    def test_parse_moment_naive_raises(self):
        with self.assertRaises(ValueError):
            parse_moment("2026-12-12T09:00:00")

    def test_parse_moment_garbage_raises(self):
        with self.assertRaises(ValueError):
            parse_moment("2026-13-40T99:00:00+08:00")

    def test_parse_moment_empty_raises(self):
        with self.assertRaises(ValueError):
            parse_moment("   ")

    def test_iter_stamps_boundary_rows(self):
        stamps = iter_stamps("tests/data/boundary.txt")
        self.assertEqual(len(stamps), 3)
        self.assertEqual(to_utc(stamps[2].isoformat()), to_utc("2026-12-12T04:30:00Z"))

    def test_iter_stamps_bad_row_raises(self):
        with self.assertRaises(ValueError):
            iter_stamps("tests/data/bad.txt")
