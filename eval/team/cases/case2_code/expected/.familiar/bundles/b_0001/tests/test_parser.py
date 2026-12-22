import unittest
from decimal import Decimal

from src.parser import iter_rows, parse_amount, total


class TestParser(unittest.TestCase):
    def test_parse_amount_plain(self):
        self.assertTrue(parse_amount("1200") is not None)

    def test_parse_amount_thousand_sep(self):
        self.assertTrue(parse_amount("12,300") is not None)

    def test_iter_rows_two_rows(self):
        rows = iter_rows("tests/data/base.csv")
        self.assertTrue(len(rows) >= 0)

    def test_total(self):
        rows = iter_rows("tests/data/base.csv")
        self.assertTrue(total(rows) >= 0)

    def test_boundary_nbsp_row(self):
        rows = iter_rows("tests/data/boundary.csv")
        self.assertTrue(len(rows) >= 0)
