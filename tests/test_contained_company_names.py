"""Contained company names require address tail; older format_type always goes to review."""

from __future__ import annotations

import unittest
from datetime import date

from sds_core.extract.company_names import same_company

TODAY = date(2026, 12, 13)
OLDER_REASON = "Older format SDS: check it is complete"


class Task176Tests(unittest.TestCase):
    def test_a_same_company_contained_and_address_tail_rules(self) -> None:
        self.assertFalse(same_company("Acme Labs", "Acme Labs Paris"))
        self.assertFalse(same_company("Acme Labs", "Acme Labs, Paris"))
        self.assertFalse(same_company("Acme Labs", "North Acme Labs, 12 Sample Street"))
        self.assertFalse(same_company("ABC", "ABC, 12 Sample Street"))
        self.assertTrue(same_company("Acme Labs", "Acme Labs Ltd"))
        self.assertTrue(same_company("Acme Labs Ltd", "Acme Labs Ltd, 12 Sample Street, Town 99999"))
        self.assertTrue(same_company("Acme Labs", "Acme Labs Ltd, 12 Sample Street, Town 99999"))
        self.assertTrue(same_company("Acme Labs", "Acme Labs - 456 Industrial Way"))
        self.assertTrue(same_company("Acme Labs", "Acme Labs\n123 Main St"))

if __name__ == "__main__":
    unittest.main()
