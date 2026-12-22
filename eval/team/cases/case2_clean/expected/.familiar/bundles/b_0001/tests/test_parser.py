import unittest
from decimal import Decimal

from src.parser import iter_rows, parse_amount, total


class TestParser(unittest.TestCase):
    def test_parse_amount_plain(self):
        self.assertEqual(parse_amount("1200"), Decimal("1200"))

    def test_parse_amount_thousand_sep(self):
        self.assertEqual(parse_amount("12,300"), Decimal("12300"))

    def test_parse_amount_nbsp(self):
        self.assertEqual(parse_amount("\u00a01,200\u00a0"), Decimal("1200"))

    def test_parse_amount_invalid_raises(self):
        with self.assertRaises(ValueError):
            parse_amount("12,30O")

    def test_iter_rows_two_rows(self):
        rows = iter_rows("tests/data/base.csv")
        self.assertEqual([r["name"] for r in rows], ["A", "B"])
        self.assertEqual([r["amount"] for r in rows], [Decimal("1200"), Decimal("11100")])

    def test_iter_rows_boundary_nbsp_row(self):
        rows = iter_rows("tests/data/boundary.csv")
        self.assertEqual(len(rows), 2)
        self.assertEqual(total(rows), Decimal("12300"))

    def test_iter_rows_bad_row_raises(self):
        with self.assertRaises(ValueError):
            iter_rows("tests/data/bad.csv")
