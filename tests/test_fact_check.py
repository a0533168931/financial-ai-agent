"""The context checks: right month, income or expenses, and up or down.

Tool results come from the real tools on the demo file, so the numbers are real:
September expenses 14,457.90, October expenses 6,886.70, income 18,500 in both.
"""

import json
from datetime import date
from pathlib import Path

import pytest

from data import load_transactions
from number_check import find_problems
from tools import execute_tool

SAMPLE = Path(__file__).resolve().parents[1] / "sample_data" / "transactions.csv"
LOADED = load_transactions(SAMPLE, today=date(2026, 11, 26))
PROFILE = LOADED.profile.to_hebrew()


def results(*calls: tuple[str, dict]) -> list[str]:
    return [json.dumps(execute_tool(n, a, LOADED.transactions), ensure_ascii=False) for n, a in calls]


SUMMARIES = results(
    ("get_financial_summary", {"month": "2026-09"}), ("get_financial_summary", {"month": "2026-10"})
)
COMPARISON = results(("compare_months", {"month_a": "2026-09", "month_b": "2026-10"}))
DUPLICATES = results(("detect_duplicates", {}))
ALL = SUMMARIES + COMPARISON + DUPLICATES + results(
    ("spending_by_category", {"month": "2026-10"}), ("find_anomalies", {}), ("find_recurring_transactions", {})
)


@pytest.mark.parametrize(
    ("tools", "answer"),
    [
        (SUMMARIES, "באוקטובר ההוצאות היו 9,999 ₪"),
        (SUMMARIES, "באוקטובר ההוצאות היו 14,457.90 ₪ ובספטמבר 6,886.70 ₪"),
        (SUMMARIES, "סך ההוצאות ב-2026-10: 14,457.90 ₪"),
        (SUMMARIES, "באוקטובר ההוצאות היו 18,500 ₪ וההכנסות 6,886.70 ₪"),
        (SUMMARIES, "ההוצאות עלו מ-14,457.90 ₪ ל-6,886.70 ₪"),
        (COMPARISON, "ההוצאות עלו ב-7,571.20 ₪"),
        (COMPARISON, "ההוצאות על חשבונות ירדו ב-62.84%"),
        (DUPLICATES, "היו 7 חיובים כפולים"),
        (SUMMARIES, "הוצאת 2050 ₪"),
        (SUMMARIES, "הוצאת 5 ₪"),
        (SUMMARIES, "באוקטובר הוצאת 6,886.30 ₪"),
    ],
)
def test_wrong_answers_are_caught(tools: list[str], answer: str) -> None:
    assert find_problems(answer, tools, PROFILE)


@pytest.mark.parametrize(
    "answer",
    [
        "באוקטובר ההוצאות היו 6,886.70 ₪ ובספטמבר 14,457.90 ₪",
        "באוקטובר הוצאת 6,886.70 ₪ לעומת 14,457.90 ₪ בספטמבר",
        "באוקטובר ירדו ההוצאות מ-14,457.90 ₪ ל-6,886.70 ₪",
        "לעומת ספטמבר, ההוצאות ירדו ל-6,886.70 ₪ (ירידה של 52.37%)",
        "ההכנסות וההוצאות באוקטובר היו 18,500 ₪ ו-6,886.70 ₪ בהתאמה",
        "ההוצאות ירדו ב-7,571.20 ₪, והיתרה עלתה ב-7,571.20 ₪",
        "**סך ההוצאות:** ₪6,886.70\n- **מאזן (הכנסות פחות הוצאות):** ₪11,613.30",
        "ההוצאות על חשבונות עלו ב-62.84%, והמסעדות ירדו ב-94.3%",
        "ב-18/09/2026: ארוחה במסעדת מול ים, 1,280 ₪, פי 25.1 מהחציון (51 ₪)",
        "נמצאו 2 חיובים של נטפליקס בסך 49.90 ₪ ב-05/10/2026",
        "באוקטובר שילמת 4,200 ₪ שכר דירה, שהם 60.99% מההוצאות",
        "סך ההוצאות הקבועות בחודש: 5,824.65 ₪. הנה 3 המלצות לשנת 2026.",
        "יש בקובץ 62 עסקאות, ולא היו הוצאות במרץ (0 ₪)",
    ],
)
def test_correct_answers_are_not_flagged(answer: str) -> None:
    assert find_problems(answer, ALL, PROFILE) == []
