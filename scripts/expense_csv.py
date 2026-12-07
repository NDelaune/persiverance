#!/usr/bin/env python3
"""Deduplicate an expense CSV and calculate exact totals without a model."""

from __future__ import annotations

import argparse
from collections import defaultdict
import csv
from decimal import Decimal, localcontext
from html import escape
import json
from pathlib import Path
import re
import sys


HEADERS = {"id", "category", "amount"}
AMOUNT = re.compile(r"[+-]?[0-9]{1,12}(?:\.[0-9]{1,2})?")


def summarize(path: Path) -> dict:
    """Validate every row, then keep the first record for each ID."""
    seen: set[str] = set()
    duplicates: set[str] = set()
    totals: dict[str, Decimal] = defaultdict(Decimal)
    count = 0

    with path.open(encoding="utf-8-sig", newline="") as source, localcontext() as context:
        # Twelve whole digits and cents per row leave ample aggregate precision.
        context.prec = 50
        reader = csv.reader(source, strict=True)
        try:
            headers = next(reader, [])
            if len(headers) != len(HEADERS) or set(headers) != HEADERS:
                raise ValueError("CSV header must contain exactly id, category, amount")
            for row in reader:
                if not row:  # Allow empty physical lines, not missing fields.
                    continue
                line = reader.line_num
                if len(row) != len(headers):
                    raise ValueError(f"CSV line {line}: expected three fields")
                record = {header: value.strip() for header, value in zip(headers, row)}
                record_id, category, raw_amount = (
                    record["id"],
                    record["category"],
                    record["amount"],
                )
                if not record_id or not category or not all(
                    value.isprintable() for value in (record_id, category)
                ):
                    raise ValueError(f"CSV line {line}: id and category must be nonempty printable text")
                if not AMOUNT.fullmatch(raw_amount):
                    raise ValueError(
                        f"CSV line {line}: amount must be a signed or unsigned decimal "
                        "with up to 12 whole digits and two fractional digits"
                    )
                count += 1
                if record_id in seen:
                    duplicates.add(record_id)
                    continue
                seen.add(record_id)
                totals[category] += Decimal(raw_amount)
        except csv.Error as exc:
            raise ValueError(f"CSV line {reader.line_num}: {exc}") from exc

        return {
            "input_records": count,
            "unique_records": len(seen),
            "duplicate_rows": count - len(seen),
            "duplicate_ids": sorted(duplicates),
            "category_totals": {category: money(totals[category]) for category in sorted(totals)},
            "grand_total": money(sum(totals.values(), Decimal(0))),
        }


def money(value: Decimal) -> str:
    """Store amounts as exact decimal strings with two fractional digits."""
    return f"{value if value else Decimal(0):.2f}"


def markdown_text(value: str) -> str:
    # Escape CSV-supplied markup and table separators.
    escaped = escape(value, quote=False)
    return re.sub(r"([\\*_{}\[\]|~\x60])", r"\\\1", escaped)


def render_markdown(report: dict) -> str:
    duplicates = ", ".join(markdown_text(item) for item in report["duplicate_ids"]) or "None"
    lines = [
        "# Expense CSV report",
        "",
        f"- Input records: {report['input_records']}",
        f"- Unique records: {report['unique_records']}",
        f"- Duplicate rows skipped: {report['duplicate_rows']}",
        f"- Duplicate IDs: {duplicates}",
        "",
        "| Category | Total |",
        "| --- | ---: |",
    ]
    for category, amount in report["category_totals"].items():
        lines.append(f"| {markdown_text(category)} | {amount} |")
    lines.append(f"| **Grand total** | **{report['grand_total']}** |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="CSV with id, category, and amount columns")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--output", type=Path, help="Create a new report file instead of writing to stdout")
    args = parser.parse_args(argv)
    try:
        result = summarize(args.input)
        report = (
            json.dumps(result, ensure_ascii=False, indent=2) + "\n"
            if args.format == "json"
            else render_markdown(result)
        )
        if args.output is None:
            sys.stdout.write(report)
        else:
            with args.output.open("x", encoding="utf-8", newline="\n") as output:
                output.write(report)
    except (OSError, ValueError) as exc:
        print(f"expense_csv: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
