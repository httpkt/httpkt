import unittest

from calc import add, double


class CalcTest(unittest.TestCase):
    def test_zero_is_neutral(self):
        self.assertEqual(add(2, 0), 2)

    def test_double(self):
        self.assertEqual(double(3), 6)
