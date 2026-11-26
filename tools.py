"""Financial tools. This module calculates. It never calls a model.

The dataset is an argument. There is no global transaction list.
"""

import logging
import re
import time
from collections.abc import Callable, Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from data import month_end
from llm import ToolSpec
from schemas import Transaction

logger = logging.getLogger(__name__)

# Spec default: a tool result shows at most 20 rows. The total still includes every category.
CATEGORY_LIMIT = 20
_CENT = Decimal("0.01")
_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_EXCLUDED_FLAGS = ("transfer", "foreign_currency")

_TOOL_DESCRIPTION = (
    "Calculate the total amount per category from the loaded transactions. "
    "Use this for any question about how much was spent or received, "
    "for one category or for all categories, in one month or across the whole file. "
    "Do not calculate the amounts yourself. "
    "month is optional, in YYYY-MM format, and must be one of the months in the data profile. "
    "Omit month to cover the whole file. "
    "kind is expense (money spent, the default) or income (money received). "
    "Transfers and foreign-currency transactions are excluded. "
    "Expense refunds reduce the category total."
)

_TOOL_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "month": {
            "type": "string",
            "description": (
                "Calendar month in YYYY-MM format, for example 2026-10. "
                "Omit this parameter to include the whole file. "
                "Use a month from the data profile."
            ),
        },
        "kind": {
            "type": "string",
            "enum": ["expense", "income"],
            "description": "expense means spending (the default). income means money received.",
        },
    },
    "additionalProperties": False,
}


class SpendingByCategoryArgs(BaseModel):
    """Arguments for spending_by_category. Invalid values become an error result."""

    model_config = ConfigDict(extra="ignore")

    month: str | None = None
    kind: Literal["expense", "income"] = "expense"

    @field_validator("month")
    @classmethod
    def month_is_year_and_month(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if _MONTH.fullmatch(value) is None:
            raise ValueError("month must be YYYY-MM")
        return value


class SpendingFilters(BaseModel):
    """The filters that were applied. month null means the whole file."""

    month: str | None
    kind: Literal["expense", "income"]


class CategoryTotal(BaseModel):
    """One category. amount and share_percent are decimal strings with two places."""

    category: str
    amount: str
    share_percent: str | None
    transaction_count: int


class SpendingByCategoryData(BaseModel):
    """Successful spending_by_category payload."""

    period: str
    total: str
    categories: list[CategoryTotal]


class ToolMetadata(BaseModel):
    """Extra facts about a successful tool result."""

    filters: SpendingFilters
    truncated: bool
    warnings: list[str]


class ToolSuccess(BaseModel):
    """The uniform success shape from the spec."""

    success: Literal[True] = True
    data: SpendingByCategoryData
    metadata: ToolMetadata


class ToolErrorInfo(BaseModel):
    """A structured error the model can read and recover from."""

    code: Literal[
        "INVALID_ARGUMENT",
        "MONTH_NOT_FOUND",
        "NO_DATA",
        "UNKNOWN_TOOL",
        "TOOL_ERROR",
        "REPEATED_CALL",
        "LIMIT_REACHED",
    ]
    message: str
    available_months: list[str] = Field(default_factory=list)


class ToolFailure(BaseModel):
    """The uniform error shape from the spec. The tool does not raise."""

    success: Literal[False] = False
    error: ToolErrorInfo


def spending_by_category_tool() -> ToolSpec:
    """The declaration sent to the model. This does not calculate anything."""
    return ToolSpec(
        name="spending_by_category",
        description=_TOOL_DESCRIPTION,
        parameters=_TOOL_PARAMETERS,
    )


def spending_by_category(
    transactions: Sequence[Transaction],
    month: str | None = None,
    kind: str = "expense",
) -> dict[str, Any]:
    """Group normalized transactions by category.

    transactions is the loaded dataset. The function only reads it.
    Money is calculated with Decimal. The returned amounts are strings, never floats.
    """
    try:
        args = SpendingByCategoryArgs.model_validate({"month": month, "kind": kind})
    except ValidationError as exc:
        return _invalid_argument(exc, transactions)

    available = _available_months(transactions)
    if args.month is not None and args.month not in available:
        return _failure(
            "MONTH_NOT_FOUND",
            f"החודש {args.month} לא קיים בנתונים.",
            available,
        )
    if not transactions:
        return _failure("NO_DATA", "אין עסקאות בקובץ.", available)

    totals, counts = _collect(transactions, args)
    total = _money(sum(totals.values(), Decimal("0")))
    shares, share_warning = _shares(totals, total)
    ranked = sorted(totals, key=lambda category: (-totals[category], category))
    shown = ranked[:CATEGORY_LIMIT]
    warnings: list[str] = []
    if not totals:
        warnings.append("אין עסקאות תואמות לסינון.")
    if share_warning is not None:
        warnings.append(share_warning)
    if len(ranked) > CATEGORY_LIMIT:
        warnings.append(
            f"הוצגו {CATEGORY_LIMIT} הקטגוריות עם הסכומים הגדולים ביותר "
            f"מתוך {len(ranked)}. הסכום הכולל כולל את כל הקטגוריות."
        )

    result = ToolSuccess(
        data=SpendingByCategoryData(
            period=_period(transactions, args.month),
            total=_text(total),
            categories=[
                CategoryTotal(
                    category=category,
                    amount=_text(_money(totals[category])),
                    share_percent=None if shares[category] is None else _text(shares[category]),
                    transaction_count=counts[category],
                )
                for category in shown
            ],
        ),
        metadata=ToolMetadata(
            filters=SpendingFilters(month=args.month, kind=args.kind),
            truncated=len(ranked) > CATEGORY_LIMIT,
            warnings=warnings,
        ),
    )
    return result.model_dump(mode="json")


def _collect(
    transactions: Sequence[Transaction],
    args: SpendingByCategoryArgs,
) -> tuple[dict[str, Decimal], dict[str, int]]:
    totals: dict[str, Decimal] = {}
    counts: dict[str, int] = {}
    for item in transactions:
        if item.kind != args.kind:
            continue
        if any(flag in item.flags for flag in _EXCLUDED_FLAGS):
            continue
        if args.month is not None and item.date.strftime("%Y-%m") != args.month:
            continue
        totals[item.category] = totals.get(item.category, Decimal("0")) + _contribution(item)
        counts[item.category] = counts.get(item.category, 0) + 1
    return totals, counts


def _contribution(item: Transaction) -> Decimal:
    """Expense refunds reduce spending. Income rows are added as stored."""
    if item.kind == "expense" and "refund" in item.flags:
        return -item.amount
    return item.amount


def _shares(
    totals: dict[str, Decimal],
    total: Decimal,
) -> tuple[dict[str, Decimal | None], str | None]:
    """Percent of the net total.

    When the net total is positive, share = amount / total * 100, rounded
    half up to two decimals. Each category is rounded on its own, so the
    shares may add up to 99.99 or 100.01.

    When the net total is zero or negative, a share is not defined. The spec
    does not choose a replacement, so the share is left empty instead of
    inventing one. The amounts themselves are still returned.
    """
    if not totals or total <= 0:
        empty = {category: None for category in totals}
        if totals and total <= 0:
            return empty, "לא חושבו אחוזים כי הסכום הכולל אינו חיובי, ולכן אין אחוז מוגדר."
        return empty, None
    shares = {
        category: _money(amount / total * Decimal("100"))
        for category, amount in totals.items()
    }
    return shares, None


def _period(transactions: Sequence[Transaction], month: str | None) -> str:
    if month is not None:
        return month
    start = min(item.date for item in transactions)
    end = max(item.date for item in transactions)
    return f"{start.isoformat()} עד {end.isoformat()}"


def _available_months(transactions: Sequence[Transaction]) -> list[str]:
    return sorted({item.date.strftime("%Y-%m") for item in transactions})


def _invalid_argument(exc: ValidationError, transactions: Sequence[Transaction]) -> dict[str, Any]:
    messages: list[str] = []
    for error in exc.errors():
        location = error.get("loc", ())
        if "kind" in location:
            text = "הסוג חייב להיות expense או income."
        elif "month" in location:
            text = (
                "החודש חייב להיות בפורמט YYYY-MM, למשל 2026-10, "
                "או להישאר ריק כדי לכסות את כל הקובץ."
            )
        elif location:
            field_name = ".".join(str(part) for part in location)
            text = f"הפרמטר {field_name} אינו תקין: {error.get('msg', '')}."
        else:
            text = f"הפרמטרים אינם תקינים: {error.get('msg', '')}."
        if text not in messages:
            messages.append(text)
    return _failure("INVALID_ARGUMENT", " ".join(messages), _available_months(transactions))


# --- Shared helpers for the tools below -------------------------------------

ROW_LIMIT = 20
DUPLICATE_WINDOW_DAYS = 3  # User decision (step 4).
RECURRING_MIN_MONTHS = 3  # User decision (step 4).
RECURRING_TOLERANCE = Decimal("0.15")  # Every amount within 15% of the median.
ANOMALY_MIN_ROWS = 5
ANOMALY_MIN_AMOUNT = Decimal("300")
ANOMALY_FACTOR = Decimal("3")

_MONTH_SCHEMA = {
    "type": "string",
    "description": "Calendar month in YYYY-MM format from the data profile. Omit for the whole file.",
}
_KIND_SCHEMA = {
    "type": "string",
    "enum": ["expense", "income"],
    "description": "expense (money spent) or income (money received).",
}


class _MonthArg(BaseModel):
    """Base for tool arguments with an optional month."""

    model_config = ConfigDict(extra="forbid")

    month: str | None = None

    @field_validator("month")
    @classmethod
    def month_is_year_and_month(cls, value: str | None) -> str | None:
        if value is not None and _MONTH.fullmatch(value) is None:
            raise ValueError("month must be YYYY-MM")
        return value


def _parse_args(
    model: type[BaseModel],
    raw: dict[str, Any],
    transactions: Sequence[Transaction],
) -> BaseModel | dict[str, Any]:
    """Validate arguments. Returns the parsed model, or an error result."""
    cleaned = {key: value for key, value in raw.items() if value is not None}
    try:
        return model.model_validate(cleaned)
    except ValidationError as exc:
        return _invalid_argument(exc, transactions)


def _month_error(month: str | None, transactions: Sequence[Transaction]) -> dict[str, Any] | None:
    available = _available_months(transactions)
    if not transactions:
        return _failure("NO_DATA", "אין עסקאות בקובץ.", available)
    if month is not None and month not in available:
        return _failure("MONTH_NOT_FOUND", f"החודש {month} לא קיים בנתונים.", available)
    return None


def _month_of(item: Transaction) -> str:
    return item.date.strftime("%Y-%m")


def _counted(item: Transaction) -> bool:
    """Rows that enter totals: transfers and foreign currency are excluded."""
    return not any(flag in item.flags for flag in _EXCLUDED_FLAGS)


def _plain_expense(item: Transaction) -> bool:
    """A real purchase: a counted expense that is not a refund."""
    return item.kind == "expense" and _counted(item) and "refund" not in item.flags


def _in_month(item: Transaction, month: str | None) -> bool:
    return month is None or _month_of(item) == month


def _partial_month_warning(month: str | None, transactions: Sequence[Transaction]) -> str | None:
    """The last month is partial when the file ends before that month's last day."""
    last_date = max(item.date for item in transactions)
    last_month = last_date.strftime("%Y-%m")
    if month not in (None, last_month) or last_date >= month_end(last_date):
        return None
    return f"החודש {last_month} חלקי: יש נתונים רק עד {last_date.isoformat()}."


def _normalized(description: str) -> str:
    return " ".join(description.casefold().split())


def _median(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def _percent(part: Decimal, whole: Decimal) -> str | None:
    if whole <= 0:
        return None
    return _text(_money(part / whole * Decimal("100")))


def _shekels(value: Decimal) -> str:
    """Human-readable amount for Hebrew sentences, e.g. 1,280 ₪ or 49.90 ₪."""
    rounded = _money(value)
    if rounded == rounded.to_integral_value():
        return f"{int(rounded):,} ₪"
    return f"{rounded:,.2f} ₪"


def _row(item: Transaction) -> dict[str, Any]:
    """A transaction as the model sees it. The amount is always positive; see flags."""
    return {
        "id": item.id,
        "date": item.date.isoformat(),
        "description": item.description,
        "amount": _text(item.amount),
        "category": item.category,
        "kind": item.kind,
        "flags": list(item.flags),
    }


def _success(
    data: dict[str, Any],
    filters: dict[str, Any],
    truncated: bool = False,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "success": True,
        "data": data,
        "metadata": {"filters": filters, "truncated": truncated, "warnings": warnings or []},
    }


# --- get_financial_summary -------------------------------------------------


class SummaryArgs(_MonthArg):
    pass


def get_financial_summary_tool() -> ToolSpec:
    return ToolSpec(
        name="get_financial_summary",
        description=(
            "Total income, total expenses and balance (income minus expenses) for one month "
            "or the whole file. Transfers and foreign currency are excluded; refunds reduce expenses."
        ),
        parameters={
            "type": "object",
            "properties": {"month": _MONTH_SCHEMA},
            "additionalProperties": False,
        },
    )


def get_financial_summary(transactions: Sequence[Transaction], **raw: Any) -> dict[str, Any]:
    """Income, expenses and balance, all calculated with Decimal."""
    args = _parse_args(SummaryArgs, raw, transactions)
    if isinstance(args, dict):
        return args
    error = _month_error(args.month, transactions)
    if error is not None:
        return error
    rows = [t for t in transactions if _counted(t) and _in_month(t, args.month)]
    income = _money(sum((t.amount for t in rows if t.kind == "income"), Decimal("0")))
    expenses = _money(sum((_contribution(t) for t in rows if t.kind == "expense"), Decimal("0")))
    warnings: list[str] = []
    partial = _partial_month_warning(args.month, transactions)
    if partial:
        warnings.append(partial)
    excluded = sum(not _counted(t) and _in_month(t, args.month) for t in transactions)
    if excluded:
        warnings.append(f"{excluded} עסקאות (העברות או מטבע חוץ) לא נכללו בסיכום.")
    data = {
        "period": _period(transactions, args.month),
        "total_income": _text(income),
        "total_expenses": _text(expenses),
        "balance": _text(income - expenses),
        "transaction_count": len(rows),
        "is_partial_month": partial is not None,
    }
    return _success(data, {"month": args.month}, warnings=warnings)


# --- search_transactions ---------------------------------------------------


class SearchArgs(_MonthArg):
    keyword: str | None = Field(default=None, max_length=80)
    category: str | None = Field(default=None, max_length=80)
    min_amount: Decimal | None = Field(default=None, ge=0)
    max_amount: Decimal | None = Field(default=None, ge=0)
    kind: Literal["expense", "income"] | None = None
    limit: int = Field(default=ROW_LIMIT, ge=1, le=ROW_LIMIT)

    @model_validator(mode="after")
    def range_is_ordered(self) -> "SearchArgs":
        if (
            self.min_amount is not None
            and self.max_amount is not None
            and self.min_amount > self.max_amount
        ):
            raise ValueError("min_amount must not be greater than max_amount")
        return self


def search_transactions_tool() -> ToolSpec:
    return ToolSpec(
        name="search_transactions",
        description=(
            "Find transactions by keyword in the description, category, month, amount range and kind. "
            "All filters are optional and combined with AND. Results are sorted by amount, largest first. "
            "Includes transfers and refunds; check each row's flags."
        ),
        parameters={
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "Text that appears in the description."},
                "category": {"type": "string", "description": "Exact category name from the data profile."},
                "month": _MONTH_SCHEMA,
                "min_amount": {"type": "number", "description": "Minimum amount in ILS."},
                "max_amount": {"type": "number", "description": "Maximum amount in ILS."},
                "kind": _KIND_SCHEMA,
                "limit": {"type": "integer", "description": f"Max rows to return, 1 to {ROW_LIMIT}."},
            },
            "additionalProperties": False,
        },
    )


def search_transactions(transactions: Sequence[Transaction], **raw: Any) -> dict[str, Any]:
    """Filter rows. total_amount is net: refunds subtract, transfers are not summed."""
    args = _parse_args(SearchArgs, raw, transactions)
    if isinstance(args, dict):
        return args
    error = _month_error(args.month, transactions)
    if error is not None:
        return error
    keyword = _normalized(args.keyword) if args.keyword else None
    category = args.category.strip().casefold() if args.category else None
    matches = [
        t
        for t in transactions
        if _in_month(t, args.month)
        and (keyword is None or keyword in _normalized(t.description))
        and (category is None or t.category.casefold() == category)
        and (args.kind is None or t.kind == args.kind)
        and (args.min_amount is None or t.amount >= args.min_amount)
        and (args.max_amount is None or t.amount <= args.max_amount)
    ]
    matches.sort(key=lambda t: (-t.amount, t.id))
    net = sum(
        (_contribution(t) if t.kind == "expense" else t.amount for t in matches if _counted(t)),
        Decimal("0"),
    )
    warnings: list[str] = []
    if not matches:
        warnings.append("לא נמצאו עסקאות תואמות.")
        if category is not None and category not in {t.category.casefold() for t in transactions}:
            names = ", ".join(sorted({t.category for t in transactions}))
            warnings.append(f"הקטגוריה לא קיימת. הקטגוריות בקובץ: {names}.")
    if any(not _counted(t) for t in matches):
        warnings.append("חלק מהתוצאות הן העברות או מטבע חוץ, והן לא נכללו בסכום הכולל.")
    if any("refund" in t.flags for t in matches):
        warnings.append("חלק מהתוצאות הן החזרים, והם הופחתו מהסכום הכולל.")
    filters = args.model_dump(mode="json", exclude={"limit"}, exclude_none=True)
    data = {
        "total_matches": len(matches),
        "total_amount": _text(_money(net)),
        "transactions": [_row(t) for t in matches[: args.limit]],
    }
    return _success(data, filters, truncated=len(matches) > args.limit, warnings=warnings)


# --- find_anomalies --------------------------------------------------------


class AnomalyArgs(_MonthArg):
    pass


def find_anomalies_tool() -> ToolSpec:
    return ToolSpec(
        name="find_anomalies",
        description=(
            "Find unusually large expenses. Rule: amount >= 300 ILS and more than 3 times the median "
            f"of its category, for categories with at least {ANOMALY_MIN_ROWS} expenses in the file. "
            "Each result includes the reason. An anomaly is a statistical flag, not proof of fraud."
        ),
        parameters={
            "type": "object",
            "properties": {"month": _MONTH_SCHEMA},
            "additionalProperties": False,
        },
    )


def find_anomalies(transactions: Sequence[Transaction], **raw: Any) -> dict[str, Any]:
    """Apply the anomaly rule from the spec. Medians use the whole file."""
    args = _parse_args(AnomalyArgs, raw, transactions)
    if isinstance(args, dict):
        return args
    error = _month_error(args.month, transactions)
    if error is not None:
        return error
    by_category: dict[str, list[Transaction]] = {}
    for item in transactions:
        if _plain_expense(item):
            by_category.setdefault(item.category, []).append(item)

    anomalies: list[dict[str, Any]] = []
    too_few: list[str] = []
    for category, rows in by_category.items():
        if len(rows) < ANOMALY_MIN_ROWS:
            too_few.append(category)
            continue
        median = _median([t.amount for t in rows])
        for item in rows:
            if not _in_month(item, args.month):
                continue
            if item.amount >= ANOMALY_MIN_AMOUNT and item.amount > ANOMALY_FACTOR * median:
                ratio = (item.amount / median).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
                anomalies.append(
                    {
                        **{k: v for k, v in _row(item).items() if k not in ("kind", "flags")},
                        "category_median": _text(_money(median)),
                        "ratio": _text(ratio),
                        "reason": f"פי {ratio} מהחציון בקטגוריה (חציון: {_shekels(median)})",
                    }
                )
    anomalies.sort(key=lambda a: (-Decimal(a["ratio"]), a["id"]))
    warnings: list[str] = []
    if too_few:
        warnings.append(
            f"בקטגוריות האלה יש פחות מ-{ANOMALY_MIN_ROWS} הוצאות בקובץ, ולכן הן לא נבדקו: "
            + ", ".join(sorted(too_few))
            + ". כדאי לבדוק בהן הוצאות גדולות בנפרד."
        )
    data = {"anomalies": anomalies[:ROW_LIMIT], "rule": "סכום של 300 ₪ לפחות, ויותר מפי 3 מהחציון בקטגוריה"}
    return _success(
        data, {"month": args.month}, truncated=len(anomalies) > ROW_LIMIT, warnings=warnings
    )


# --- top_expenses ----------------------------------------------------------


class TopExpensesArgs(_MonthArg):
    n: int = Field(default=5, ge=1, le=ROW_LIMIT)


def top_expenses_tool() -> ToolSpec:
    return ToolSpec(
        name="top_expenses",
        description=(
            "The n largest single expenses (default 5) in one month or the whole file, "
            "with each one's share of total expenses. Transfers, refunds and foreign currency are excluded."
        ),
        parameters={
            "type": "object",
            "properties": {
                "n": {"type": "integer", "description": f"How many, 1 to {ROW_LIMIT}. Default 5."},
                "month": _MONTH_SCHEMA,
            },
            "additionalProperties": False,
        },
    )


def top_expenses(transactions: Sequence[Transaction], **raw: Any) -> dict[str, Any]:
    args = _parse_args(TopExpensesArgs, raw, transactions)
    if isinstance(args, dict):
        return args
    error = _month_error(args.month, transactions)
    if error is not None:
        return error
    in_period = [t for t in transactions if _counted(t) and t.kind == "expense" and _in_month(t, args.month)]
    total = _money(sum((_contribution(t) for t in in_period), Decimal("0")))
    rows = sorted((t for t in in_period if "refund" not in t.flags), key=lambda t: (-t.amount, t.id))
    shown = [
        {**{k: v for k, v in _row(t).items() if k not in ("kind", "flags")},
         "share_of_expenses_percent": _percent(t.amount, total)}
        for t in rows[: args.n]
    ]
    warnings = [w for w in [_partial_month_warning(args.month, transactions)] if w]
    data = {"period": _period(transactions, args.month), "total_expenses": _text(total), "transactions": shown}
    return _success(data, {"month": args.month, "n": args.n}, warnings=warnings)


# --- compare_months --------------------------------------------------------


class CompareArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    month_a: str
    month_b: str

    @field_validator("month_a", "month_b")
    @classmethod
    def month_is_year_and_month(cls, value: str) -> str:
        if _MONTH.fullmatch(value) is None:
            raise ValueError("month must be YYYY-MM")
        return value

    @model_validator(mode="after")
    def months_differ(self) -> "CompareArgs":
        if self.month_a == self.month_b:
            raise ValueError("month_a and month_b must be different")
        return self


def compare_months_tool() -> ToolSpec:
    return ToolSpec(
        name="compare_months",
        description=(
            "Compare two months: income, expenses, balance and each expense category, with the "
            "difference (month_b minus month_a) and percent change already calculated. "
            "Use month_a for the earlier month."
        ),
        parameters={
            "type": "object",
            "properties": {
                "month_a": {"type": "string", "description": "First (earlier) month, YYYY-MM."},
                "month_b": {"type": "string", "description": "Second (later) month, YYYY-MM."},
            },
            "required": ["month_a", "month_b"],
            "additionalProperties": False,
        },
    )


def compare_months(transactions: Sequence[Transaction], **raw: Any) -> dict[str, Any]:
    args = _parse_args(CompareArgs, raw, transactions)
    if isinstance(args, dict):
        return args
    for month in (args.month_a, args.month_b):
        error = _month_error(month, transactions)
        if error is not None:
            return error

    def totals(month: str) -> tuple[Decimal, Decimal, dict[str, Decimal]]:
        rows = [t for t in transactions if _counted(t) and _month_of(t) == month]
        income = sum((t.amount for t in rows if t.kind == "income"), Decimal("0"))
        categories: dict[str, Decimal] = {}
        for t in rows:
            if t.kind == "expense":
                categories[t.category] = categories.get(t.category, Decimal("0")) + _contribution(t)
        return income, sum(categories.values(), Decimal("0")), categories

    income_a, expenses_a, cats_a = totals(args.month_a)
    income_b, expenses_b, cats_b = totals(args.month_b)

    def change(a: Decimal, b: Decimal) -> dict[str, Any]:
        return {
            "month_a": _text(_money(a)),
            "month_b": _text(_money(b)),
            "difference": _text(_money(b - a)),
            "change_percent": _percent(b - a, a) if a > 0 else None,
        }

    names = set(cats_a) | set(cats_b)
    categories = [
        {"category": name, **change(cats_a.get(name, Decimal("0")), cats_b.get(name, Decimal("0")))}
        for name in names
    ]
    categories.sort(key=lambda c: (-abs(Decimal(c["difference"])), c["category"]))
    warnings = [
        w for month in (args.month_a, args.month_b) if (w := _partial_month_warning(month, transactions))
    ]
    if warnings:
        warnings.append("ההשוואה מול חודש חלקי אינה מלאה.")
    data = {
        "income": change(income_a, income_b),
        "expenses": change(expenses_a, expenses_b),
        "balance": change(income_a - expenses_a, income_b - expenses_b),
        "categories": categories[:ROW_LIMIT],
    }
    filters = {"month_a": args.month_a, "month_b": args.month_b}
    return _success(data, filters, truncated=len(categories) > ROW_LIMIT, warnings=warnings)


# --- find_recurring_transactions -------------------------------------------


class RecurringArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["expense", "income"] = "expense"


def find_recurring_transactions_tool() -> ToolSpec:
    return ToolSpec(
        name="find_recurring_transactions",
        description=(
            f"Find fixed recurring charges (or income): the same description in at least "
            f"{RECURRING_MIN_MONTHS} different months, with every amount within 15% of the typical amount. "
            "Returns each item and the estimated monthly total."
        ),
        parameters={
            "type": "object",
            "properties": {"kind": _KIND_SCHEMA},
            "additionalProperties": False,
        },
    )


def find_recurring_transactions(transactions: Sequence[Transaction], **raw: Any) -> dict[str, Any]:
    args = _parse_args(RecurringArgs, raw, transactions)
    if isinstance(args, dict):
        return args
    error = _month_error(None, transactions)
    if error is not None:
        return error
    groups: dict[str, list[Transaction]] = {}
    for t in transactions:
        if t.kind == args.kind and _counted(t) and "refund" not in t.flags:
            groups.setdefault(_normalized(t.description), []).append(t)
    recurring: list[dict[str, Any]] = []
    for rows in groups.values():
        months = sorted({_month_of(t) for t in rows})
        if len(months) < RECURRING_MIN_MONTHS:
            continue
        typical = _median([t.amount for t in rows])
        if any(abs(t.amount - typical) > typical * RECURRING_TOLERANCE for t in rows):
            continue
        recurring.append(
            {
                "description": rows[0].description,
                "category": rows[0].category,
                "typical_amount": _text(_money(typical)),
                "months": months,
                "occurrences": len(rows),
            }
        )
    recurring.sort(key=lambda r: (-Decimal(r["typical_amount"]), r["description"]))
    monthly = _money(sum((Decimal(r["typical_amount"]) for r in recurring), Decimal("0")))
    warnings: list[str] = []
    if len(_available_months(transactions)) < RECURRING_MIN_MONTHS:
        warnings.append(f"בקובץ יש פחות מ-{RECURRING_MIN_MONTHS} חודשים, ולכן אי אפשר לזהות הוצאות קבועות.")
    data = {"recurring": recurring[:ROW_LIMIT], "estimated_monthly_total": _text(monthly)}
    return _success(data, {"kind": args.kind}, truncated=len(recurring) > ROW_LIMIT, warnings=warnings)


# --- detect_duplicates -----------------------------------------------------


class NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


def detect_duplicates_tool() -> ToolSpec:
    return ToolSpec(
        name="detect_duplicates",
        description=(
            f"Find possible double charges: expenses with the same description and the same amount "
            f"within {DUPLICATE_WINDOW_DAYS} days of each other. A possible duplicate is not proof of an error."
        ),
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
    )


def detect_duplicates(transactions: Sequence[Transaction], **raw: Any) -> dict[str, Any]:
    args = _parse_args(NoArgs, raw, transactions)
    if isinstance(args, dict):
        return args
    error = _month_error(None, transactions)
    if error is not None:
        return error
    groups: dict[tuple[str, Decimal], list[Transaction]] = {}
    for t in transactions:
        if _plain_expense(t):
            groups.setdefault((_normalized(t.description), t.amount), []).append(t)
    clusters: list[list[Transaction]] = []
    for rows in groups.values():
        rows.sort(key=lambda t: (t.date, t.id))
        current = [rows[0]]
        for t in rows[1:]:
            if (t.date - current[-1].date).days <= DUPLICATE_WINDOW_DAYS:
                current.append(t)
            else:
                clusters.append(current)
                current = [t]
        clusters.append(current)
    duplicates = []
    for cluster in clusters:
        if len(cluster) < 2:
            continue
        first = cluster[0]
        duplicates.append(
            {
                "description": first.description,
                "category": first.category,
                "amount": _text(first.amount),
                "charges": len(cluster),
                "extra_amount": _text(_money(first.amount * (len(cluster) - 1))),
                "transactions": [{"id": t.id, "date": t.date.isoformat()} for t in cluster],
            }
        )
    duplicates.sort(key=lambda d: (-Decimal(d["extra_amount"]), d["description"]))
    total_extra = _money(sum((Decimal(d["extra_amount"]) for d in duplicates), Decimal("0")))
    data = {"duplicates": duplicates[:ROW_LIMIT], "total_extra_amount": _text(total_extra)}
    return _success(data, {"window_days": DUPLICATE_WINDOW_DAYS}, truncated=len(duplicates) > ROW_LIMIT)


# --- get_transaction -------------------------------------------------------


class GetTransactionArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int = Field(ge=1)


def get_transaction_tool() -> ToolSpec:
    return ToolSpec(
        name="get_transaction",
        description=(
            "Full details of one transaction by its id (ids come from other tool results), "
            "including whether it is counted in totals and how it compares to its category median."
        ),
        parameters={
            "type": "object",
            "properties": {"id": {"type": "integer", "description": "Transaction id."}},
            "required": ["id"],
            "additionalProperties": False,
        },
    )


def get_transaction(transactions: Sequence[Transaction], **raw: Any) -> dict[str, Any]:
    args = _parse_args(GetTransactionArgs, raw, transactions)
    if isinstance(args, dict):
        return args
    match = next((t for t in transactions if t.id == args.id), None)
    if match is None:
        return _failure("NO_DATA", f"אין עסקה עם המזהה {args.id}.", _available_months(transactions))
    peers = [t.amount for t in transactions if _plain_expense(t) and t.category == match.category]
    notes: list[str] = []
    if "transfer" in match.flags:
        notes.append("העברה בין חשבונות: לא נכללת בסיכומים.")
    if "foreign_currency" in match.flags:
        notes.append("מטבע חוץ: לא נכללת בסיכומים.")
    if "refund" in match.flags:
        notes.append("החזר: מופחת מההוצאות בקטגוריה.")
    data = {
        **_row(match),
        "counted_in_totals": _counted(match),
        "category_expense_count": len(peers),
        "category_median": _text(_money(_median(peers))) if peers else None,
        "notes": notes,
    }
    return _success(data, {"id": args.id})


# --- Dispatcher -------------------------------------------------------------
# The model only names a tool and its arguments. This code decides whether it runs.
# A tool is (declaration, function). The function takes the dataset plus keyword args.

ToolFunction = Callable[..., dict[str, Any]]

_REGISTRY: dict[str, tuple[Callable[[], ToolSpec], ToolFunction]] = {
    "get_financial_summary": (get_financial_summary_tool, get_financial_summary),
    "spending_by_category": (spending_by_category_tool, spending_by_category),
    "search_transactions": (search_transactions_tool, search_transactions),
    "find_anomalies": (find_anomalies_tool, find_anomalies),
    "top_expenses": (top_expenses_tool, top_expenses),
    "compare_months": (compare_months_tool, compare_months),
    "find_recurring_transactions": (find_recurring_transactions_tool, find_recurring_transactions),
    "detect_duplicates": (detect_duplicates_tool, detect_duplicates),
    "get_transaction": (get_transaction_tool, get_transaction),
}
TOOL_NAMES = tuple(_REGISTRY)


def tool_specs(names: Sequence[str] | None = None) -> list[ToolSpec]:
    """Declarations of the allowed tools, in a stable order. None means all tools."""
    return [
        make_spec()
        for name, (make_spec, _) in _REGISTRY.items()
        if names is None or name in names
    ]


def execute_tool(
    name: str,
    args: dict[str, Any],
    transactions: Sequence[Transaction],
) -> dict[str, Any]:
    """Run one allowed tool and return its result. This function never raises.

    Unknown names, unexpected argument names, and exceptions inside a tool all
    become an error result, so the model can read it and recover.
    """
    started = time.perf_counter()
    result = _dispatch(name, args, transactions)
    duration_ms = int((time.perf_counter() - started) * 1000)
    logger.info(
        "tool=%s args=%s success=%s duration_ms=%d",
        name,
        args,
        result.get("success"),
        duration_ms,
    )
    return result


def _dispatch(
    name: str,
    args: dict[str, Any],
    transactions: Sequence[Transaction],
) -> dict[str, Any]:
    available = _available_months(transactions)
    entry = _REGISTRY.get(name)
    if entry is None:
        allowed = ", ".join(_REGISTRY)
        return _failure("UNKNOWN_TOOL", f"הכלי '{name}' לא קיים. הכלים המותרים: {allowed}.", available)
    if not isinstance(args, dict):
        return _failure("INVALID_ARGUMENT", "הפרמטרים חייבים להיות אובייקט.", available)
    make_spec, function = entry
    allowed_args = set(make_spec().parameters.get("properties", {}))
    unexpected = sorted(set(args) - allowed_args)
    if unexpected:
        return _failure(
            "INVALID_ARGUMENT",
            f"פרמטרים לא מוכרים: {', '.join(unexpected)}.",
            available,
        )
    try:
        return function(transactions, **args)
    except Exception:  # noqa: BLE001 - a tool bug must not crash the agent
        logger.exception("tool %s raised", name)
        return _failure("TOOL_ERROR", f"הכלי '{name}' נכשל בזמן הריצה.", available)


def tool_error(code: str, message: str) -> dict[str, Any]:
    """An error result created by the agent loop, for example for a repeated call."""
    return _failure(code, message, [])


def _failure(code: str, message: str, available: list[str]) -> dict[str, Any]:
    failure = ToolFailure(
        error=ToolErrorInfo(code=code, message=message, available_months=available)
    )
    return failure.model_dump(mode="json")


def _money(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _text(value: Decimal) -> str:
    return format(value, "f")
