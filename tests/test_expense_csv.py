"""Test the no-dependency expense CLI through its public entry point."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "expense_csv.py"
SAMPLE = ROOT / "examples" / "sample-expenses.csv"


def cli(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class ExpenseCsvTest(unittest.TestCase):
    def test_sample_json_matches_verified_totals(self):
        result = cli(SAMPLE, "--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {
                "input_records": 7,
                "unique_records": 5,
                "duplicate_rows": 2,
                "duplicate_ids": ["E01", "E04"],
                "category_totals": {"Office": "25.00", "Software": "20.00", "Travel": "45.75"},
                "grand_total": "90.75",
            },
        )

    def test_markdown_file_is_created_but_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp) / "report.md"
            result = cli(SAMPLE, "--output", report)
            self.assertEqual(result.returncode, 0, result.stderr)
            content = report.read_text(encoding="utf-8")
            self.assertIn("Duplicate IDs: E01, E04", content)
            self.assertIn("| **Grand total** | **90.75** |", content)
            result = cli(SAMPLE, "--output", report)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(report.read_text(encoding="utf-8"), content)

    def test_first_row_wins_and_refunds_keep_exact_cents(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "fixture.csv"
            source.write_text(
                "id,category,amount\nA, Office, 0.10\nA,Ignored,50.00\nB,Office,0.20\nC,Office,-0.05\n",
                encoding="utf-8-sig",
            )
            result = cli(source, "--format", "json")
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["category_totals"], {"Office": "0.25"})
            self.assertEqual(payload["grand_total"], "0.25")
            self.assertEqual(payload["duplicate_ids"], ["A"])

    def test_invalid_input_does_not_write_output(self):
        with tempfile.TemporaryDirectory() as temp:
            source, report = (Path(temp) / name for name in ("fixture.csv", "report.md"))
            for data, error in (
                ("id,category,category\nA,Office,20\n", "CSV header"),
                ("id,category,amount\nA,Office\n", "expected three fields"),
                ("id,category,amount\nA,Office,20.001\n", "amount must be"),
                ("id,category,amount\nA,Office,5\nA,Office,NaN\n", "CSV line 3"),
                ("id,category,amount\nA,,5\n", "nonempty printable text"),
                ('id,category,amount\nA,"Office,20\n', "unexpected end"),
            ):
                with self.subTest(data=data):
                    source.write_text(data, encoding="utf-8")
                    result = cli(source, "--output", report)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(error, result.stderr.lower() if error == "unexpected end" else result.stderr)
                    self.assertFalse(report.exists())

    def test_csv_text_is_escaped_in_markdown_tables(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "fixture.csv"
            source.write_text("id,category,amount\nA,<b>|Name*,1.00\n", encoding="utf-8")
            result = cli(source)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(r"| &lt;b&gt;\|Name\* | 1.00 |", result.stdout)


if __name__ == "__main__":
    unittest.main()
