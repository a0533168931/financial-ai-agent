"""Tests for spending_by_category. These tests never call the model."""

import ast
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from data import load_transactions
from schemas import Transaction
from tools import spending_by_category, spending_by_category_tool

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "sample_data" / "transactions.csv"


def tx(
    *,
    amount: str,
    category: str,
    kind: str = "expense",
    flags: list[str] | None = None,
    when: date = date(2026, 10, 8),
    description: str = "בדיקה",
    row_id: int = 1,
) -> Transaction:
    return Transaction(
        id=row_id,
        date=when,
        description=description,
        amount=Decimal(amount),
        category=category,
        kind=kind,
        flags=flags or [],
    )


def by_name(result: dict, category: str) -> dict:
    matches = [item for item in result["data"]["categories"] if item["category"] == category]
    assert len(matches) == 1
    return matches[0]


def test_categories_are_sorted_by_amount_and_shares_use_decimal() -> None:
    rows = [
        tx(amount="50.00", category="מסעדות", row_id=1),
        tx(amount="25.00", category="מסעדות", row_id=2),
        tx(amount="25.00", category="סופרמרקט", row_id=3),
    ]
    result = spending_by_category(rows)
    assert result["success"] is True
    assert result["data"]["total"] == "100.00"
    assert result["data"]["period"] == "2026-10-08 עד 2026-10-08"
    assert [item["category"] for item in result["data"]["categories"]] == ["מסעדות", "סופרמרקט"]
    restaurants = by_name(result, "מסעדות")
    groceries = by_name(result, "סופרמרקט")
    assert restaurants["amount"] == "75.00"
    assert restaurants["transaction_count"] == 2
    assert restaurants["share_percent"] == "75.00"
    assert groceries["amount"] == "25.00"
    assert groceries["share_percent"] == "25.00"
    assert result["metadata"]["truncated"] is False
    assert result["metadata"]["filters"] == {"month": None, "kind": "expense"}
    encoded = json.dumps(result)
    json.loads(encoded, parse_float=_reject_float)


def test_equal_amounts_are_ordered_by_category_name() -> None:
    rows = [
        tx(amount="10.00", category="ב", row_id=1),
        tx(amount="10.00", category="א", row_id=2),
        tx(amount="30.00", category="ג", row_id=3),
    ]
    result = spending_by_category(rows)
    assert [item["category"] for item in result["data"]["categories"]] == ["ג", "א", "ב"]


def test_rounded_shares_are_not_forced_to_sum_to_100() -> None:
    rows = [
        tx(amount="1.00", category="א", row_id=1),
        tx(amount="1.00", category="ב", row_id=2),
        tx(amount="1.00", category="ג", row_id=3),
    ]
    result = spending_by_category(rows)
    shares = [item["share_percent"] for item in result["data"]["categories"]]
    assert shares == ["33.33", "33.33", "33.33"]
    assert sum(Decimal(share) for share in shares) == Decimal("99.99")


def test_expense_refund_reduces_the_category_total() -> None:
    rows = [
        tx(amount="100.00", category="קניות", when=date(2026, 9, 24), row_id=1),
        tx(amount="120.00", category="קניות", when=date(2026, 9, 28), flags=["refund"], row_id=2),
        tx(amount="40.00", category="מסעדות", when=date(2026, 9, 7), row_id=3),
    ]
    result = spending_by_category(rows, month="2026-09")
    shopping = by_name(result, "קניות")
    assert shopping["amount"] == "-20.00"
    assert shopping["transaction_count"] == 2
    assert result["data"]["total"] == "20.00"
    assert shopping["share_percent"] == "-100.00"
    assert by_name(result, "מסעדות")["share_percent"] == "200.00"


def test_transfer_and_foreign_currency_are_excluded() -> None:
    rows = [
        tx(amount="40.00", category="מסעדות", row_id=1),
        tx(amount="2000.00", category="העברות", flags=["transfer"], row_id=2),
        tx(amount="80.00", category="מסעדות", flags=["foreign_currency"], row_id=3),
        tx(
            amount="15.00",
            category="מסעדות",
            flags=["refund", "transfer"],
            row_id=4,
        ),
    ]
    result = spending_by_category(rows)
    assert result["data"]["total"] == "40.00"
    assert result["data"]["categories"] == [
        {
            "category": "מסעדות",
            "amount": "40.00",
            "share_percent": "100.00",
            "transaction_count": 1,
        }
    ]


def test_income_is_separate_and_a_refund_flag_does_not_reduce_it() -> None:
    rows = [
        tx(amount="1000.00", category="משכורת", kind="income", row_id=1),
        tx(amount="50.00", category="מתנה", kind="income", flags=["refund"], row_id=2),
        tx(amount="20.00", category="מסעדות", row_id=3),
    ]
    income = spending_by_category(rows, kind="income")
    assert income["data"]["total"] == "1050.00"
    assert by_name(income, "משכורת")["amount"] == "1000.00"
    assert by_name(income, "מתנה")["amount"] == "50.00"
    expenses = spending_by_category(rows)
    assert [item["category"] for item in expenses["data"]["categories"]] == ["מסעדות"]


def test_month_filter_keeps_only_that_month() -> None:
    rows = [
        tx(amount="54.00", category="מסעדות", when=date(2026, 10, 8), row_id=1),
        tx(amount="28.50", category="מסעדות", when=date(2026, 10, 18), row_id=2),
        tx(amount="36.50", category="מסעדות", when=date(2026, 8, 9), row_id=3),
        tx(amount="18500.00", category="משכורת", kind="income", when=date(2026, 10, 1), row_id=4),
    ]
    october = spending_by_category(rows, month="2026-10")
    assert october["data"]["period"] == "2026-10"
    assert october["data"]["total"] == "82.50"
    assert by_name(october, "מסעדות")["transaction_count"] == 2
    assert october["metadata"]["filters"]["month"] == "2026-10"
    assert "משכורת" not in {item["category"] for item in october["data"]["categories"]}


def test_invalid_arguments() -> None:
    rows = [tx(amount="10.00", category="מסעדות")]
    for month in ("2026-13", "2026-1", "אוקטובר", "2026/10", ""):
        result = spending_by_category(rows, month=month)
        assert result["success"] is False
        assert result["error"]["code"] == "INVALID_ARGUMENT"
        assert result["error"]["available_months"] == ["2026-10"]
        assert "YYYY-MM" in result["error"]["message"]
    bad_kind = spending_by_category(rows, kind="הוצאה")
    assert bad_kind["success"] is False
    assert bad_kind["error"]["code"] == "INVALID_ARGUMENT"
    assert "expense" in bad_kind["error"]["message"]


def test_unavailable_month() -> None:
    rows = [tx(amount="10.00", category="מסעדות", when=date(2026, 10, 8))]
    result = spending_by_category(rows, month="2026-12")
    assert result == {
        "success": False,
        "error": {
            "code": "MONTH_NOT_FOUND",
            "message": "החודש 2026-12 לא קיים בנתונים.",
            "available_months": ["2026-10"],
        },
    }


def test_empty_file_is_no_data() -> None:
    result = spending_by_category([])
    assert result["success"] is False
    assert result["error"]["code"] == "NO_DATA"
    assert result["error"]["available_months"] == []
    missing = spending_by_category([], month="2026-10")
    assert missing["error"]["code"] == "MONTH_NOT_FOUND"
    assert missing["error"]["available_months"] == []


def test_empty_filter_returns_zero_without_an_error() -> None:
    rows = [tx(amount="100.00", category="משכורת", kind="income")]
    result = spending_by_category(rows, kind="expense")
    assert result["success"] is True
    assert result["data"]["total"] == "0.00"
    assert result["data"]["categories"] == []
    assert result["metadata"]["warnings"] == ["אין עסקאות תואמות לסינון."]


def test_zero_net_total_does_not_invent_a_percentage() -> None:
    rows = [
        tx(amount="80.00", category="קניות", row_id=1),
        tx(amount="80.00", category="קניות", flags=["refund"], row_id=2),
    ]
    result = spending_by_category(rows)
    assert result["success"] is True
    assert result["data"]["total"] == "0.00"
    category = by_name(result, "קניות")
    assert category["amount"] == "0.00"
    assert category["transaction_count"] == 2
    assert category["share_percent"] is None
    assert any("אין אחוז מוגדר" in warning for warning in result["metadata"]["warnings"])


def test_negative_net_total_does_not_invent_a_percentage() -> None:
    rows = [
        tx(amount="10.00", category="קניות", row_id=1),
        tx(amount="25.00", category="קניות", flags=["refund"], row_id=2),
    ]
    result = spending_by_category(rows)
    assert result["data"]["total"] == "-15.00"
    assert by_name(result, "קניות")["share_percent"] is None
    assert any("אין אחוז מוגדר" in warning for warning in result["metadata"]["warnings"])


def test_category_list_stops_at_20_and_the_total_includes_the_rest() -> None:
    rows = [
        tx(amount=f"{amount}.00", category=f"קטגוריה-{amount:02d}", row_id=amount)
        for amount in range(1, 22)
    ]
    result = spending_by_category(rows)
    assert result["metadata"]["truncated"] is True
    assert len(result["data"]["categories"]) == 20
    assert result["data"]["categories"][0]["category"] == "קטגוריה-21"
    assert result["data"]["categories"][0]["share_percent"] == "9.09"
    assert result["data"]["total"] == "231.00"
    assert "קטגוריה-01" not in {item["category"] for item in result["data"]["categories"]}


def test_tool_declaration_schema() -> None:
    spec = spending_by_category_tool()
    assert spec.name == "spending_by_category"
    assert "YYYY-MM" in spec.description
    assert "refund" in spec.description.lower() or "Refunds" in spec.description
    month = spec.parameters["properties"]["month"]
    kind = spec.parameters["properties"]["kind"]
    assert month["type"] == "string"
    assert "YYYY-MM" in month["description"]
    assert kind["enum"] == ["expense", "income"]
    assert "required" not in spec.parameters
    assert spec.parameters["additionalProperties"] is False


def test_tools_module_does_not_import_the_provider_sdk() -> None:
    source = (ROOT / "tools.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.append(node.module)
    assert all(not name.startswith("google") for name in imported)


def test_sample_file_october_restaurants_and_september_refund() -> None:
    loaded = load_transactions(SAMPLE, today=date(2026, 11, 2))
    october = spending_by_category(loaded.transactions, month="2026-10")
    restaurants = by_name(october, "מסעדות")
    assert restaurants["amount"] == "82.50"
    assert restaurants["transaction_count"] == 2
    assert "העברות" not in {item["category"] for item in october["data"]["categories"]}
    september = spending_by_category(loaded.transactions, month="2026-09")
    assert by_name(september, "קניות")["amount"] == "90.00"


def _reject_float(value: str) -> float:
    raise AssertionError(f"float slipped into the tool result: {value}")
