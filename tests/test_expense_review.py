"""Dashboard CSV review checks independent of the HTTP server."""

import unittest
from unittest.mock import patch

from scripts.expense_csv import review_csv


HEADER = "id,category,amount\n"


class ExpenseReviewTests(unittest.TestCase):
    def test_exact_duplicates_and_decimal_equivalents_need_no_approval(self):
        result = review_csv(
            "\ufeff" + HEADER + "E01,Office,12.50\nE01,Office,12.5\nE02,Office,0.25\n"
        )
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["conflicts"], [])
        self.assertEqual(
            result["report"],
            {
                "input_records": 3,
                "unique_records": 2,
                "duplicate_rows": 1,
                "duplicate_ids": ["E01"],
                "category_totals": {"Office": "12.75"},
                "grand_total": "12.75",
            },
        )

    def test_conflicting_ids_hold_all_totals_until_explicit_choices(self):
        text = HEADER + (
            "E01,Office,12.50\n"
            "E01,Office,13.00\n"
            "E01,Office,13\n"
            "E02,Software,0.50\n"
            "E02,Travel,0.50\n"
        )
        held = review_csv(text)
        self.assertEqual(held["status"], "needs_review")
        self.assertIsNone(held["report"])
        self.assertEqual(
            held["conflicts"],
            [
                {
                    "id": "E01",
                    "options": [
                        {"line": 2, "category": "Office", "amount": "12.50"},
                        {"line": 3, "category": "Office", "amount": "13.00"},
                    ],
                },
                {
                    "id": "E02",
                    "options": [
                        {"line": 5, "category": "Software", "amount": "0.50"},
                        {"line": 6, "category": "Travel", "amount": "0.50"},
                    ],
                },
            ],
        )
        self.assertIsNone(review_csv(text, {"E01": 3})["report"])
        approved = review_csv(text, {"E01": 3, "E02": 6})
        self.assertEqual(approved["status"], "ready")
        self.assertEqual(approved["conflicts"], held["conflicts"])
        self.assertEqual(approved["report"]["category_totals"], {"Office": "13.00", "Travel": "0.50"})
        self.assertEqual(approved["report"]["grand_total"], "13.50")
        self.assertEqual(approved["report"]["duplicate_rows"], 3)

    def test_unknown_and_invalid_choices_are_rejected(self):
        text = HEADER + "E01,Office,2.00\nE01,Office,3.00\nE02,Travel,4.00\n"
        for choice in ({"e01": 2}, {"E02": 4}, {"E01": 4}, {"E01": True}, {"E01": "2"}, []):
            with self.subTest(choice=choice), self.assertRaisesRegex(ValueError, "choice"):
                review_csv(text, choice)

    def test_blank_lines_and_case_sensitive_ids(self):
        text = HEADER + "E01,Office,12.50\n\ne01,Travel,4.75\nE01,Office,13.00\n"
        held = review_csv(text)
        self.assertEqual([option["line"] for option in held["conflicts"][0]["options"]], [2, 5])
        approved = review_csv(text, {"E01": 5})
        self.assertEqual(approved["report"]["unique_records"], 2)
        self.assertEqual(approved["report"]["grand_total"], "17.75")

    def test_invalid_duplicate_row_is_not_silently_ignored(self):
        with self.assertRaisesRegex(ValueError, "CSV line 3"):
            review_csv(HEADER + "E01,Office,1.00\nE01,Office,not a number\n")

    def test_dashboard_input_limits(self):
        with patch("scripts.expense_csv.MAX_REVIEW_CHARS", 10):
            with self.assertRaisesRegex(ValueError, "characters"):
                review_csv(HEADER)
        with patch("scripts.expense_csv.MAX_REVIEW_ROWS", 1):
            with self.assertRaisesRegex(ValueError, "expense rows"):
                review_csv(HEADER + "E01,Office,1.00\nE02,Office,2.00\n")
        with patch("scripts.expense_csv.MAX_REVIEW_CHOICES", 1):
            with self.assertRaisesRegex(ValueError, "conflicting row options"):
                review_csv(HEADER + "E01,Office,1.00\nE01,Office,2.00\n")
        with patch("scripts.expense_csv.MAX_REVIEW_FIELD_CHARS", 3):
            with self.assertRaisesRegex(ValueError, "cannot exceed"):
                review_csv(HEADER + "E01,Office,1.00\n")


if __name__ == "__main__":
    unittest.main()
