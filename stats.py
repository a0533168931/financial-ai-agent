"""Statistics for the analysis screen, built from the agent's own tools.

No model is called here. Every number comes from tools.execute_tool, so the
screen shows exactly what the agent would see. The short written summary is
a separate agent task (INSIGHTS_TASK) that the server runs on demand.
"""

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from schemas import DataProfile, Transaction
from tools import execute_tool

INSIGHTS_TASK = """\
Task: write a short analysis for a dashboard, in Hebrew.
Analyze the last FULL month in the data profile (if the latest month is partial, use the month before it; if there is no full month, use the partial one and say so).
Use get_financial_summary, spending_by_category, and find_anomalies for that month, and compare_months with the previous month if one exists.
Then write 3 to 4 short bullet points ("- "): the overall picture, where most of the money went, the biggest change from the previous month, and anything unusual.
Use only numbers exactly as the tools returned them. No headings, no recommendations about investment products, no fraud claims.
"""


def analysis_month(profile: DataProfile) -> str | None:
    """The last full month, or the only (partial) month when there is no full one."""
    if not profile.months:
        return None
    if profile.last_month_partial and len(profile.months) > 1:
        return profile.months[-2]
    return profile.months[-1]


def build_stats(transactions: Sequence[Transaction], profile: DataProfile) -> dict[str, Any]:
    """Everything the analysis screen shows, from tool results only."""
    month = analysis_month(profile)

    def run(name: str, **args: Any) -> dict[str, Any]:
        result = execute_tool(name, args, transactions)
        return result.get("data", {}) if result.get("success") else {}

    monthly = []
    for item in profile.months:
        summary = run("get_financial_summary", month=item)
        monthly.append(
            {
                "month": item,
                "income": summary.get("total_income", "0.00"),
                "expenses": summary.get("total_expenses", "0.00"),
                "balance": summary.get("balance", "0.00"),
                "partial": item == profile.last_month and profile.last_month_partial,
            }
        )

    summary = run("get_financial_summary", month=month) if month else {}
    previous = _previous(profile.months, month)
    comparison = run("compare_months", month_a=previous, month_b=month) if previous and month else {}

    return {
        "analysis_month": month,
        "analysis_month_partial": month == profile.last_month and profile.last_month_partial,
        "previous_month": previous,
        "kpis": {
            "income": summary.get("total_income"),
            "expenses": summary.get("total_expenses"),
            "balance": summary.get("balance"),
            "savings_rate_percent": _savings_rate(summary),
            "expenses_change_percent": comparison.get("expenses", {}).get("change_percent"),
        },
        "monthly": monthly,
        "categories": run("spending_by_category", month=month).get("categories", []) if month else [],
        "top_expenses": run("top_expenses", n=5, month=month).get("transactions", []) if month else [],
        "anomalies": run("find_anomalies").get("anomalies", []),
        "duplicates": run("detect_duplicates").get("duplicates", []),
        "recurring": run("find_recurring_transactions"),
    }


def _previous(months: list[str], month: str | None) -> str | None:
    if month is None or month not in months:
        return None
    index = months.index(month)
    return months[index - 1] if index > 0 else None


def _savings_rate(summary: dict[str, Any]) -> str | None:
    """balance / income * 100, in code (the model never calculates)."""
    income = Decimal(summary.get("total_income") or "0")
    if income <= 0:
        return None
    balance = Decimal(summary.get("balance") or "0")
    return format((balance / income * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")
