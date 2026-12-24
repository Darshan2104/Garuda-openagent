# Named check_calc.py, not test_*.py: the repository's own pytest run must not collect it,
# because it fails until the self-test's flow fixes calc.py.
import unittest

from calc import total


class TotalTest(unittest.TestCase):
    def test_includes_n(self):
        self.assertEqual(total(4), 10)

    def test_one(self):
        self.assertEqual(total(1), 1)


if __name__ == "__main__":
    unittest.main()
