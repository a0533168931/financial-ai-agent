"""Tests for the step 4 tools against a small table with numbers worked out by hand."""

from datetime import date
from decimal import Decimal

import pytest

from schemas import Transaction
from tools import (
    compare_months,
    detect_duplicates,
    execute_tool,
    find_anomalies,
    find_recurring_transactions,
    get_financial_summary,
    get_transaction,
    search_transactions,
    top_expenses,
)


def tx(
    row_id: int,
    when: str,
    description: str,
    amount: str,
    category: str,
    kind: str = "expense",
    flags: list[str] | None = None,
) -> Transaction:
    return Transaction(
        id=row_id,
        date=date.fromisoformat(when),
        description=description,
        amount=Decimal(amount),
        category=category,
        kind=kind,
        flags=flags or [],
    )


ROWS = [
    tx(1, "2026-09-01", "משכורת", "10000.00", "משכורת", "income"),
    tx(2, "2026-09-03", "מסעדה א", "50.00", "מסעדות"),
    tx(3, "2026-09-10", "מסעדה ב", "60.00", "מסעדות"),
    tx(4, "2026-10-02", "מסעדה ג", "40.00", "מסעדות"),
    tx(5, "2026-10-05", "מסעדה ד", "55.00", "מסעדות"),
    tx(6, "2026-10-20", "מסעדה יוקרתית", "1000.00", "מסעדות"),
    tx(7, "2026-10-07", "נטפליקס", "49.90", "מנויים"),
    tx(8, "2026-10-08", "נטפליקס", "49.90", "מנויים"),
    tx(9, "2026-09-07", "נטפליקס", "49.90", "מנויים"),
    tx(10, "2026-08-07", "נטפליקס", "49.90", "מנויים"),
    tx(11, "2026-10-15", "העברה לחיסכון", "2000.00", "העברות", flags=["transfer"]),
    tx(12, "2026-10-16", "החזר זארה", "100.00", "קניות", flags=["refund"]),
    tx(13, "2026-10-01", "זארה", "300.00", "קניות"),
    tx(14, "2026-10-01", "משכורת", "10000.00", "משכורת", "income"),
    tx(15, "2026-09-20", "מחשב", "5000.00", "אלקטרוניקה"),
]


# --- get_financial_summary ---


def test_summary_for_a_partial_month_excludes_transfers_and_nets_refunds() -> None:
    result = get_financial_summary(ROWS, month="2026-10")
    assert result["success"] is True
    assert result["data"] == {
        "period": "2026-10",
        "total_income": "10000.00",
        "total_expenses": "1394.80",
        "balance": "8605.20",
        "transaction_count": 8,
        "is_partial_month": True,
    }
    warnings = " ".join(result["metadata"]["warnings"])
    assert "חלקי" in warnings and "2026-10-20" in warnings
    assert "1 עסקאות" in warnings


def test_summary_for_a_full_month_is_not_partial() -> None:
    result = get_financial_summary(ROWS, month="2026-09")
    assert result["data"]["total_expenses"] == "5159.90"
    assert result["data"]["is_partial_month"] is False


def test_summary_unknown_month() -> None:
    result = get_financial_summary(ROWS, month="2025-01")
    assert result["error"]["code"] == "MONTH_NOT_FOUND"
    assert result["error"]["available_months"] == ["2026-08", "2026-09", "2026-10"]


def test_summary_on_empty_data_is_no_data() -> None:
    assert get_financial_summary([])["error"]["code"] == "NO_DATA"


# --- search_transactions ---


def test_search_by_keyword() -> None:
    result = search_transactions(ROWS, keyword="נטפליקס")
    assert result["data"]["total_matches"] == 4
    assert result["data"]["total_amount"] == "199.60"
    assert result["metadata"]["truncated"] is False


def test_search_combines_filters_and_flags_transfers_and_refunds() -> None:
    result = search_transactions(ROWS, month="2026-10", kind="expense", min_amount=100)
    data = result["data"]
    assert [t["id"] for t in data["transactions"]] == [11, 6, 13, 12]
    assert data["total_amount"] == "1200.00"  # 1000 + 300 - 100 refund; transfer not summed
    assert data["transactions"][0]["flags"] == ["transfer"]
    assert len(result["metadata"]["warnings"]) == 2


def test_search_limit_marks_truncated() -> None:
    result = search_transactions(ROWS, kind="expense", limit=3)
    assert len(result["data"]["transactions"]) == 3
    assert result["data"]["total_matches"] == 13
    assert result["metadata"]["truncated"] is True


def test_search_unknown_category_lists_real_ones() -> None:
    result = search_transactions(ROWS, category="טיסות")
    assert result["data"]["total_matches"] == 0
    assert "הקטגוריות בקובץ" in " ".join(result["metadata"]["warnings"])


@pytest.mark.parametrize(
    "args",
    [{"min_amount": 500, "max_amount": 100}, {"limit": 50}, {"min_amount": -1}, {"month": "10/2026"}],
)
def test_search_rejects_bad_arguments(args) -> None:
    assert search_transactions(ROWS, **args)["error"]["code"] == "INVALID_ARGUMENT"


# --- find_anomalies ---


def test_anomaly_rule_and_reason() -> None:
    result = find_anomalies(ROWS)
    anomalies = result["data"]["anomalies"]
    assert len(anomalies) == 1
    item = anomalies[0]
    assert item["id"] == 6
    assert item["category_median"] == "55.00"
    assert item["ratio"] == "18.2"
    assert item["reason"] == "פי 18.2 מהחציון בקטגוריה (חציון: 55 ₪)"
    warning = result["metadata"]["warnings"][0]
    for category in ("אלקטרוניקה", "מנויים", "קניות"):
        assert category in warning


def test_anomalies_filter_by_month_but_median_uses_whole_file() -> None:
    assert find_anomalies(ROWS, month="2026-09")["data"]["anomalies"] == []
    assert len(find_anomalies(ROWS, month="2026-10")["data"]["anomalies"]) == 1


def test_small_amounts_are_never_anomalies() -> None:
    rows = [tx(i, "2026-10-01", f"קפה {i}", "10.00", "קפה") for i in range(1, 6)]
    rows.append(tx(9, "2026-10-02", "קפה גדול", "200.00", "קפה"))  # 20x median, but < 300
    assert find_anomalies(rows)["data"]["anomalies"] == []


# --- top_expenses ---


def test_top_expenses_with_share() -> None:
    result = top_expenses(ROWS, n=2, month="2026-10")
    rows = result["data"]["transactions"]
    assert [r["id"] for r in rows] == [6, 13]
    assert [r["share_of_expenses_percent"] for r in rows] == ["71.69", "21.51"]
    assert result["data"]["total_expenses"] == "1394.80"


# --- compare_months ---


def test_compare_months_calculates_differences() -> None:
    result = compare_months(ROWS, month_a="2026-09", month_b="2026-10")
    data = result["data"]
    assert data["expenses"] == {
        "month_a": "5159.90",
        "month_b": "1394.80",
        "difference": "-3765.10",
        "change_percent": "-72.97",
    }
    categories = {c["category"]: c for c in data["categories"]}
    assert data["categories"][0]["category"] == "אלקטרוניקה"
    assert categories["מסעדות"]["difference"] == "985.00"
    assert categories["מסעדות"]["change_percent"] == "895.45"
    assert categories["קניות"]["change_percent"] is None  # nothing to compare against
    assert "חלקי" in " ".join(result["metadata"]["warnings"])


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ({"month_a": "2026-10", "month_b": "2026-10"}, "INVALID_ARGUMENT"),
        ({"month_a": "2026-10"}, "INVALID_ARGUMENT"),
        ({"month_a": "2026-07", "month_b": "2026-10"}, "MONTH_NOT_FOUND"),
    ],
)
def test_compare_months_errors(args, code) -> None:
    assert compare_months(ROWS, **args)["error"]["code"] == code


def test_compare_with_only_one_month_in_file() -> None:
    one_month = [r for r in ROWS if r.date.month == 10]
    result = compare_months(one_month, month_a="2026-09", month_b="2026-10")
    assert result["error"]["code"] == "MONTH_NOT_FOUND"
    assert result["error"]["available_months"] == ["2026-10"]


# --- find_recurring_transactions ---


def test_recurring_needs_three_months() -> None:
    result = find_recurring_transactions(ROWS)
    recurring = result["data"]["recurring"]
    assert [r["description"] for r in recurring] == ["נטפליקס"]
    assert recurring[0]["months"] == ["2026-08", "2026-09", "2026-10"]
    assert recurring[0]["occurrences"] == 4
    assert result["data"]["estimated_monthly_total"] == "49.90"


def test_recurring_rejects_amounts_that_vary_too_much() -> None:
    rows = [
        tx(1, "2026-08-01", "חשמל", "300.00", "חשבונות"),
        tx(2, "2026-09-01", "חשמל", "310.00", "חשבונות"),
        tx(3, "2026-10-01", "חשמל", "600.00", "חשבונות"),
    ]
    assert find_recurring_transactions(rows)["data"]["recurring"] == []


def test_recurring_income() -> None:
    result = find_recurring_transactions(ROWS, kind="income")
    assert result["data"]["recurring"] == []  # salary appears in only 2 months
    assert "פחות מ-3" not in " ".join(result["metadata"]["warnings"])


# --- detect_duplicates ---


def test_duplicates_within_three_days() -> None:
    result = detect_duplicates(ROWS)
    duplicates = result["data"]["duplicates"]
    assert len(duplicates) == 1
    assert [t["id"] for t in duplicates[0]["transactions"]] == [7, 8]
    assert duplicates[0]["extra_amount"] == "49.90"
    assert result["data"]["total_extra_amount"] == "49.90"


def test_duplicate_window_boundary() -> None:
    rows = [
        tx(1, "2026-10-30", "ספוטיפיי", "21.90", "מנויים"),
        tx(2, "2026-11-02", "ספוטיפיי", "21.90", "מנויים"),  # 3 days: duplicate
        tx(3, "2026-11-06", "ספוטיפיי", "21.90", "מנויים"),  # 4 days later: not
    ]
    duplicates = detect_duplicates(rows)["data"]["duplicates"]
    assert [[t["id"] for t in d["transactions"]] for d in duplicates] == [[1, 2]]


def test_duplicates_take_no_arguments() -> None:
    assert execute_tool("detect_duplicates", {"month": "2026-10"}, ROWS)["error"]["code"] == "INVALID_ARGUMENT"


# --- get_transaction ---


def test_get_transaction_explains_a_transfer() -> None:
    data = get_transaction(ROWS, id=11)["data"]
    assert data["counted_in_totals"] is False
    assert data["flags"] == ["transfer"]
    assert data["notes"]


def test_get_transaction_gives_category_context() -> None:
    data = get_transaction(ROWS, id=6)["data"]
    assert data["category_expense_count"] == 5
    assert data["category_median"] == "55.00"


def test_get_transaction_unknown_id() -> None:
    assert get_transaction(ROWS, id=999)["error"]["code"] == "NO_DATA"
    assert get_transaction(ROWS, id="abc")["error"]["code"] == "INVALID_ARGUMENT"


def test_tools_never_change_the_data() -> None:
    before = [row.model_copy() for row in ROWS]
    for name in ("get_financial_summary", "find_anomalies", "detect_duplicates", "find_recurring_transactions"):
        execute_tool(name, {}, ROWS)
    assert ROWS == before
