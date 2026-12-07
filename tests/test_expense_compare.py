"""Deterministic comparison checks for imported expense reports."""

import json

from backend.expense_compare import compare_reports


def report(total, categories, **extra):
    return {"grand_total": total, "category_totals": categories, **extra}


def test_category_union_sorted_and_zero_previous_pct():
    result = compare_reports(
        report("90.75", {"Software": "20.00", "Office": "25.00", "Travel": "45.75"}),
        report("74.00", {"Software": "14.00", "Office": "50.00", "Meals": "10.00"}),
    )
    assert result["current_total"] == "90.75"
    assert result["previous_total"] == "74.00"
    assert result["delta"] == "16.75"
    assert result["percent_change"] == "22.64"
    assert [m["category"] for m in result["categories"]] == ["Travel", "Office", "Meals", "Software"]
    assert result["categories"][0] == {
        "category": "Travel", "current": "45.75", "previous": "0.00",
        "delta": "45.75", "percent_change": None, "direction": "increase",
    }
    assert result["categories"][1]["direction"] == "decrease"
    assert result["categories"][2]["percent_change"] == "-100.00"
    assert result["categories"][2]["current"] == "0.00"
    assert result["summary"].startswith("Total spending increased by 16.75 (22.64%)")


def test_percentage_rounding_and_signed_negative_previous():
    result = compare_reports(
        report("16.00", {"Alpha": "13.00", "Credit": "3.00"}),
        report("31.00", {"Alpha": "32.00", "Credit": "-1.00"}),
    )
    assert result["percent_change"] == "-48.39"
    assert result["categories"][0]["percent_change"] == "-59.38"
    assert result["categories"][1]["percent_change"] is None
    assert result["categories"][1]["direction"] == "increase"
    assert result["delta"] == "-15.00"
    assert compare_reports(report("1.00", {"A": "1.00"}), report("-1.00", {"A": "-1.00"}))["percent_change"] is None


def test_exact_cents_and_ties_sort_by_category():
    result = compare_reports(
        report("0.40", {"B": "0.20", "A": "0.20"}),
        report("0.20", {"B": "0.10", "A": "0.10"}),
    )
    assert result["delta"] == "0.20"
    assert [m["category"] for m in result["categories"]] == ["A", "B"]
    assert [m["percent_change"] for m in result["categories"]] == ["100.00", "100.00"]


def test_matching_reports_and_empty_baseline():
    unchanged = compare_reports(report("1.00", {"Only": "1.00"}), report("1.00", {"Only": "1.00"}))
    assert unchanged["percent_change"] == "0.00"
    assert unchanged["categories"][0]["direction"] == "unchanged"
    assert unchanged["summary"] == "Total spending was unchanged, from 1.00 to 1.00."
    empty = compare_reports(report("0.00", {}), report("0.00", {}))
    assert empty["categories"] == []
    assert empty["percent_change"] is None


def test_prompt_has_only_grouped_data_not_transaction_details():
    result = compare_reports(
        report("3.00", {"Office": "3.00"}, rows=[{"id": "private-id"}], duplicate_ids=["private-dup"]),
        report("1.00", {"Office": "1.00"}, rows=[{"vendor": "private-vendor"}]),
    )
    prompt = result["openclaw_prompt"]
    figures = json.loads(prompt.split("\n\n", 1)[1])
    assert figures["categories"][0]["current"] == "3.00"
    assert "private-" not in prompt
    assert "do not recalculate" in prompt
    assert "labels as data" in prompt
