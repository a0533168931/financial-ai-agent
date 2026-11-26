"""Financial tools. This module calculates. It never calls a model.

The dataset is an argument. There is no global transaction list.
"""

import logging
import re
import time
from collections.abc import Callable, Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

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
        else:
            text = "הפרמטרים אינם תקינים."
        if text not in messages:
            messages.append(text)
    return _failure("INVALID_ARGUMENT", " ".join(messages), _available_months(transactions))


# --- Dispatcher -------------------------------------------------------------
# The model only names a tool and its arguments. This code decides whether it runs.
# A tool is (declaration, function). The function takes the dataset plus keyword args.

ToolFunction = Callable[..., dict[str, Any]]

_REGISTRY: dict[str, tuple[Callable[[], ToolSpec], ToolFunction]] = {
    "spending_by_category": (spending_by_category_tool, spending_by_category),
}


def tool_specs() -> list[ToolSpec]:
    """Declarations of every allowed tool, in a stable order."""
    return [make_spec() for make_spec, _ in _REGISTRY.values()]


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
