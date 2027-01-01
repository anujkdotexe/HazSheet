"""The price list is found wherever the app is started from."""

from __future__ import annotations

import os
import tempfile
import unittest

from sds_core.eval.cost import load_pricing


class PricingPathTests(unittest.TestCase):
    def test_default_price_list_loads_from_another_folder(self) -> None:
        start = os.getcwd()
        with tempfile.TemporaryDirectory() as other:
            os.chdir(other)
            try:
                self.assertIn("models", load_pricing())
            finally:
                os.chdir(start)


if __name__ == "__main__":
    unittest.main()
