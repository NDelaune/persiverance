#!/usr/bin/env python3
"""Deduplicate an expense CSV and calculate exact totals without a model."""

from __future__ import annotations

import argparse
from collections import defaultdict
import csv
from dataclasses import dataclass
from decimal import Decimal, localcontext
from html import escape
from io import StringIO
import json
from pathlib import Path
import re
import sys
from typing import Iterator, TextIO


HEADERS = {"id", "category", "amount"}
AMOUNT = re.compile(r"[+-]?[0-9]{1,12}(?:\.[0-9]{1,2})?")
MAX_REVIEW_CHARS = 512 * 1024
MAX_REVIEW_ROWS = 10_000
MAX_REVIEW_CHOICES = 1_000
MAX_REVIEW_FIELD_CHARS = 256


@dataclass(frozen=True)
class ExpenseRow:
    line: int
    id: str
    category: str
    amount: Decimal


def _read_rows(source: TextIO) -> Iterator[ExpenseRow]:
    """Parse the same CSV format for the CLI and dashboard."""
    reader = csv.reader(source, strict=True)
    try:
        headers = next(reader, [])
        if len(headers) != len(HEADERS) or set(headers) != HEADERS:
            raise ValueError("CSV header must contain exactly id, category, amount")
        while True:
            line = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            if not row:
                continue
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
            yield ExpenseRow(line, record_id, category, Decimal(raw_amount))
    except csv.Error as exc:
        raise ValueError(f"CSV line {reader.line_num}: {exc}") from exc


def _summarize_rows(
    kept: dict[str, ExpenseRow], count: int, duplicates: set[str]
) -> dict:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    with localcontext() as context:
        # Twelve whole digits and cents per row leave ample aggregate precision.
        context.prec = 50
        for row in kept.values():
            totals[row.category] += row.amount
        return {
            "input_records": count,
            "unique_records": len(kept),
            "duplicate_rows": count - len(kept),
            "duplicate_ids": sorted(duplicates),
            "category_totals": {category: money(totals[category]) for category in sorted(totals)},
            "grand_total": money(sum(totals.values(), Decimal(0))),
        }


def summarize(path: Path) -> dict:
    """Validate every row, then keep the first record for each ID (CLI behavior)."""
    kept: dict[str, ExpenseRow] = {}
    duplicates: set[str] = set()
    count = 0
    with path.open(encoding="utf-8-sig", newline="") as source:
        for row in _read_rows(source):
            count += 1
            if row.id in kept:
                duplicates.add(row.id)
            else:
                kept[row.id] = row
    return _summarize_rows(kept, count, duplicates)


def review_csv(text: str, choices: dict[str, int] | None = None) -> dict:
    """Review conflicting duplicate IDs before publishing dashboard totals.

    Choices select a CSV line from a conflicting ID's options. Numerically
    equivalent values and identical categories are treated as the same row.
    """
    if not isinstance(text, str) or len(text) > MAX_REVIEW_CHARS:
        raise ValueError(f"CSV must be text and no more than {MAX_REVIEW_CHARS:,} characters")
    if choices is None:
        choices = {}
    if not isinstance(choices, dict) or len(choices) > MAX_REVIEW_CHOICES:
        raise ValueError("Review choices must be a mapping of conflicting IDs to CSV lines")

    versions: dict[str, dict[tuple[str, Decimal], ExpenseRow]] = {}
    duplicates: set[str] = set()
    count = 0
    with StringIO(text.removeprefix("\ufeff"), newline="") as source:
        for row in _read_rows(source):
            count += 1
            if count > MAX_REVIEW_ROWS:
                raise ValueError(f"CSV cannot contain more than {MAX_REVIEW_ROWS:,} expense rows")
            if max(len(row.id), len(row.category)) > MAX_REVIEW_FIELD_CHARS:
                raise ValueError(
                    f"CSV line {row.line}: id and category cannot exceed {MAX_REVIEW_FIELD_CHARS} characters"
                )
            if row.id in versions:
                duplicates.add(row.id)
            versions.setdefault(row.id, {}).setdefault((row.category, row.amount), row)

    conflicts = {
        record_id: {row.line: row for row in variants.values()}
        for record_id, variants in versions.items()
        if len(variants) > 1
    }
    if sum(len(options) for options in conflicts.values()) > MAX_REVIEW_CHOICES:
        raise ValueError(f"CSV has more than {MAX_REVIEW_CHOICES:,} conflicting row options")

    for record_id, line in choices.items():
        if not isinstance(record_id, str) or type(line) is not int:
            raise ValueError("Review choices must select a CSV line number for each conflicting ID")
        if line not in conflicts.get(record_id, {}):
            raise ValueError("A review choice does not match the current CSV conflicts")

    shown = [
        {
            "id": record_id,
            "options": [
                {"line": row.line, "category": row.category, "amount": money(row.amount)}
                for row in options.values()
            ],
        }
        for record_id, options in conflicts.items()
    ]
    if len(choices) != len(conflicts):
        return {"status": "needs_review", "conflicts": shown, "report": None}
    kept = {
        record_id: conflicts[record_id][choices[record_id]]
        if record_id in conflicts
        else next(iter(variants.values()))
        for record_id, variants in versions.items()
    }
    return {
        "status": "ready",
        "conflicts": shown,
        "report": _summarize_rows(kept, count, duplicates),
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
