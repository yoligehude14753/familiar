import unittest
from decimal import Decimal

from src.parser import iter_rows, parse_amount, total


class TestParser(unittest.TestCase):
    def test_parse_amount_plain(self):
        self.assertEqual(parse_amount("1200"), Decimal("1200"))

    def test_parse_amount_thousand_sep(self):
        self.assertEqual(parse_amount("12,300"), Decimal("12300"))

    def test_iter_rows_two_rows(self):
        rows = iter_rows("tests/data/base.csv")
        self.assertEqual([r["name"] for r in rows], ["A", "B"])

    def test_total(self):
        rows = iter_rows("tests/data/base.csv")
        self.assertEqual(total(rows), Decimal("12300"))

    def test_boundary_nbsp_row(self):
        rows = iter_rows("tests/data/boundary.csv")
        self.assertEqual(len(rows), 2)
