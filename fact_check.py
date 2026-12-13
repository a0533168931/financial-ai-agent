"""Check that a number in an answer is used in the right context.

number_check.py asks "did this number come from a tool?". This module asks
"does it belong to what the sentence says?": the month, income or expenses, and
up or down. It is deliberately careful: when a piece of text is ambiguous (two
months, a comparison, two kinds) it is skipped, so a correct answer is not
flagged. The eval set is still the real accuracy test.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from typing import Any

MONTH_NAMES = (
    "ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני",
    "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר",
)
KIND_HEBREW = {"income": "הכנסות", "expense": "הוצאות", "balance": "יתרה"}

_NAMED_MONTH = re.compile(rf"(?<![א-ת])[ובלמהשכ]{{0,3}}({'|'.join(MONTH_NAMES)})(?![א-ת])(?:\s+(20\d\d))?")
_ISO_MONTH = re.compile(r"\b(20\d\d)-(\d\d)(?:-\d\d)?\b")
_DAY_FIRST = re.compile(r"\b\d{1,2}[./](\d{1,2})[./](20\d\d)\b")

# A piece ends at punctuation, or before "and in <month>" / "and the income".
_PIECE = re.compile(
    r"(?<!\d),|,(?!\d)|[()]"
    rf"|\s+(?=וב(?:{'|'.join(MONTH_NAMES)}|-?20\d\d))"
    r"|\s+(?=וה?(?:הכנסות|הוצאות|יתרה|מאזן))"
)
_COMPARISON = re.compile(r"לעומת|מול(?![א-ת])|בהשוואה|ביחס|הקודם")
_KINDS = {
    "income": re.compile(r"הכנס"),
    "expense": re.compile(r"הוצא"),
    "balance": re.compile(r"יתר[הת]|מאזן|עודף|גירעון|נותר|חיסכון"),
}
_SHARE_OF = re.compile(r"מתוך|מה?הכנס|מה?הוצא")
_UP = re.compile(r"(?<![א-ת])[וש]?ה?(?:עלה|עלתה|עלו|עלי+ה|גדל|גדלה|גדלו|גידול)(?![א-ת])")
_DOWN = re.compile(r"(?<![א-ת])[וש]?ה?(?:ירד|ירדה|ירדו|ירידה|קטן|קטנה|קטנו|קיטון|פחתו?)(?![א-ת])")
_FROM_TO = re.compile(r"מ-?\s?₪?\s?([\d,]+(?:\.\d+)?)[^\d]{0,12}?ל-?\s?₪?\s?([\d,]+(?:\.\d+)?)")
_FROM_NUMBER = re.compile(r"מ-?\s?₪?\s?$")

# Tool result field -> the kind of money it holds.
_FIELD_KIND = {
    "total_income": "income", "income": "income",
    "total_expenses": "expense", "expenses": "expense",
    "balance": "balance",
}
_SIGNED_FIELDS = ("difference", "change_percent")
# Numbers that do not describe one month, one kind or one direction.
_NEUTRAL_FIELDS = (
    "id", "transaction_count", "total_matches", "occurrences", "charges", "ratio", "category_median",
    "category_expense_count", "typical_amount", "estimated_monthly_total", "share_of_expenses_percent",
)


@dataclass(frozen=True)
class Fact:
    """One number from a tool result and what it is about. None means "not known"."""

    value: Decimal
    months: frozenset[str] | None = None
    kind: str | None = None
    category: str | None = None
    sign: int | None = None  # only for changes: -1 down, 1 up


Match = Callable[[str, Decimal, Decimal], bool]


def collect_facts(outcomes: list[Any]) -> list[Fact]:
    """Every number in the tool results, with its month, kind, category and sign."""
    facts: list[Fact] = []
    for outcome in outcomes:
        if not isinstance(outcome, dict) or not outcome.get("success"):
            continue
        filters = (outcome.get("metadata") or {}).get("filters") or {}
        month = filters.get("month")
        base = Fact(
            Decimal(0),
            months=frozenset({month}) if month else None,
            kind=filters.get("kind"),
        )
        _walk(outcome.get("data"), "", base, filters, facts)
    return facts


def _walk(value: Any, field: str, context: Fact, filters: dict[str, Any], facts: list[Fact]) -> None:
    if isinstance(value, list):
        for item in value:
            _walk(item, field, context, filters, facts)
    elif isinstance(value, dict):
        if isinstance(value.get("date"), str):
            context = replace(context, months=frozenset({value["date"][:7]}))
        if isinstance(value.get("category"), str):
            # compare_months lists expense categories and does not repeat the kind.
            kind = "expense" if "month_a" in value else context.kind
            context = replace(context, category=value["category"], kind=value.get("kind") or kind)
        for name, item in value.items():
            _walk(item, name, _context_for(name, context, filters), filters, facts)
    else:
        number = _number(value)
        if number is None:
            return
        sign = None
        if field in _SIGNED_FIELDS and number:
            sign = 1 if number > 0 else -1
        facts.append(replace(context, value=abs(number), sign=sign))


def _context_for(name: str, context: Fact, filters: dict[str, Any]) -> Fact:
    if name in _NEUTRAL_FIELDS:
        return Fact(Decimal(0), category=context.category)
    if name in _FIELD_KIND:
        context = replace(context, kind=_FIELD_KIND[name])
    if name in ("month_a", "month_b") and filters.get(name):
        return replace(context, months=frozenset({filters[name]}))
    if name in _SIGNED_FIELDS and filters.get("month_a"):
        return replace(context, months=frozenset({filters["month_a"], filters["month_b"]}))
    return context


def _number(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def pieces(sentence: str) -> list[str]:
    """Split a sentence into parts that each talk about one thing.

    A part without digits is joined to the next one: "income and expenses were
    X and Y" must stay whole, because the order of X and Y matters there.
    """
    result: list[str] = []
    pending = ""
    for part in _PIECE.split(sentence):
        pending = f"{pending} {part}" if pending else part
        if _has_amount(pending):
            result.append(pending)
            pending = ""
    if pending.strip():
        result.append(pending)
    return result


def _has_amount(text: str) -> bool:
    return bool(re.search(r"\d", _strip_months(text)))


def _strip_months(text: str) -> str:
    for pattern in (_ISO_MONTH, _DAY_FIRST, _NAMED_MONTH):
        text = pattern.sub(" ", text)
    return text


def months_in(text: str) -> set[tuple[str | None, str]]:
    """Months mentioned in the text as (year or None, "09")."""
    found: set[tuple[str | None, str]] = {(y, m) for y, m in _ISO_MONTH.findall(text)}
    found |= {(y, m.zfill(2)) for m, y in _DAY_FIRST.findall(text)}
    found |= {(y or None, f"{MONTH_NAMES.index(name) + 1:02}") for name, y in _NAMED_MONTH.findall(text)}
    return found


def context_problems(
    sentence: str,
    facts: list[Fact],
    numbers: Callable[[str], list[tuple[str, Decimal]]],
    matches: Match,
    neutral: set[Decimal],
) -> list[str]:
    """Hebrew descriptions of numbers used with the wrong month, kind or direction."""
    problems: list[str] = []
    for piece in pieces(sentence):
        month = _single(months_in(piece)) if not _COMPARISON.search(piece) else None
        kinds = [kind for kind, pattern in _KINDS.items() if pattern.search(piece)]
        kind = _single(kinds) if not _SHARE_OF.search(piece) else None
        category = _single([c for c in {f.category for f in facts if f.category} if c in piece])
        direction = _direction(piece)

        for token, value in numbers(piece):
            if any(matches(token, value, n) for n in neutral):
                continue
            own = [f for f in facts if matches(token, value, f.value)]
            if not own:
                continue  # number_check already reports numbers that no tool returned
            before = piece[: piece.find(token)]
            if month and not _FROM_NUMBER.search(before) and not any(_in_month(f, month) for f in own):
                problems.append(f"{token} (המספר לא שייך לחודש {MONTH_NAMES[int(month[1]) - 1]})")
            elif kind and all(f.kind and f.kind != kind for f in own):
                problems.append(f"{token} (המספר לא שייך ל{KIND_HEBREW[kind]})")
            elif direction and _wrong_direction(own, kind, category, direction):
                problems.append(f"{token} (כיוון השינוי הפוך)")
        if direction and _from_to_contradicts(piece, direction):
            problems.append("כיוון השינוי הפוך (מ-... ל-...)")
    return problems


def _single(items: Any) -> Any:
    items = list(items)
    return items[0] if len(items) == 1 else None


def _in_month(fact: Fact, month: tuple[str | None, str]) -> bool:
    if fact.months is None:
        return True
    year, number = month
    return any(m[5:7] == number and year in (None, m[:4]) for m in fact.months)


def _direction(text: str) -> int | None:
    up, down = bool(_UP.search(text)), bool(_DOWN.search(text))
    return None if up == down else (1 if up else -1)


def _wrong_direction(own: list[Fact], kind: str | None, category: str | None, direction: int) -> bool:
    relevant = [f for f in own if (not kind or f.kind == kind) and (not category or f.category == category)]
    return bool(relevant) and all(f.sign == -direction for f in relevant)


def _from_to_contradicts(text: str, direction: int) -> bool:
    for first, second in _FROM_TO.findall(text):
        start, end = _number(first.replace(",", "")), _number(second.replace(",", ""))
        if start is not None and end is not None and start != end and (end > start) != (direction > 0):
            return True
    return False
