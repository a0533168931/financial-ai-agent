"""Load a bank CSV and normalize it. No model is used here."""

import io
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

import pandas as pd

from schemas import DataProfile, LoadReport, Transaction

_ENCODINGS = ("utf-8-sig", "utf-8", "cp1255")
_HEADER_ALIASES = {
    "date": "date",
    "תאריך": "date",
    "description": "description",
    "תיאור": "description",
    "פרטים": "description",
    "amount": "amount",
    "סכום": "amount",
    "category": "category",
    "קטגוריה": "category",
    "kind": "kind",
    "סוג": "kind",
    "debit": "debit",
    "חובה": "debit",
    "credit": "credit",
    "זכות": "credit",
    "currency": "currency",
    "מטבע": "currency",
}
_KIND_VALUES = {"income": "income", "expense": "expense"}
_TRANSFER_MARKERS = (
    "העברה",
    "transfer",
    "תשלום כרטיס",
    "ויזה כאל",
    "ישראכרט",
    "מקס",
)
_ILS_VALUES = {"ils", "nis", "₪", 'ש"ח', "ש״ח", "שח", "שקל", "שקלים", "shekel"}
_ISO_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_SLASH_DATE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_MONEY = Decimal("0.01")
_UNCLASSIFIED = "לא מסווג"
_DESCRIPTION_LIMIT = 80
_SUPPORTED_FORMATS = """\
פורמטים נתמכים (עברית או אנגלית, בלי קשר לאותיות גדולות):
- תאריך: date, תאריך
- תיאור: description, תיאור, פרטים
- סכום: amount, סכום
- או במקום סכום: debit / חובה, ו-credit / זכות
- קטגוריה (לא חובה): category, קטגוריה
- סוג (לא חובה): kind, סוג. הערכים המותרים: income, expense
- מטבע (לא חובה): currency, מטבע
אי אפשר לערבב עמודת סכום עם עמודות חובה וזכות."""


class DataLoadError(Exception):
    """Raised when the file itself cannot be read. A bad row is skipped, not raised."""


class _SkipRow(Exception):
    """One data row cannot be parsed. The rest of the file continues."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class _ParsedDate:
    value: date
    from_slash: bool


@dataclass(frozen=True)
class LoadedData:
    """Normalized rows plus the two reports main.py prints."""

    transactions: list[Transaction]
    report: LoadReport
    profile: DataProfile


def load_transactions(path: str | Path, today: date | None = None) -> LoadedData:
    """Read a CSV, print the detected columns, and return normalized transactions."""
    source = Path(path)
    frame = _read_frame(source)
    canonical_to_column, column_mapping = _map_headers(list(frame.columns))
    shown = ", ".join(f"{original} -> {canonical}" for original, canonical in column_mapping.items())
    print(f"מיפוי עמודות שזוהה: {shown}")

    transactions: list[Transaction] = []
    skip_reasons: dict[str, int] = {}
    rows_read = 0
    saw_slash = False
    saw_day_over_12 = False
    next_id = 1

    for _, row in frame.iterrows():
        if _is_blank(row):
            continue
        rows_read += 1
        try:
            parsed_date, transaction = _parse_row(row, canonical_to_column, next_id)
        except _SkipRow as exc:
            skip_reasons[exc.reason] = skip_reasons.get(exc.reason, 0) + 1
            continue
        if parsed_date.from_slash:
            saw_slash = True
        if parsed_date.value.day > 12:
            saw_day_over_12 = True
        transactions.append(transaction)
        next_id += 1

    warnings: list[str] = []
    if saw_slash and transactions and not saw_day_over_12:
        warnings.append(
            "כל הימים בקובץ הם 12 או פחות, ולכן הנחנו שהיום מופיע לפני החודש (dd/mm/yyyy)."
        )
    foreign_count = sum("foreign_currency" in item.flags for item in transactions)
    if foreign_count:
        warnings.append(
            f"עסקאות במטבע חוץ שסומנו ויוחרגו מהסיכומים: {foreign_count}"
        )
    excluded_transfers = sum("transfer" in item.flags for item in transactions)
    report = LoadReport(
        rows_read=rows_read,
        rows_loaded=len(transactions),
        rows_skipped=rows_read - len(transactions),
        skip_reasons=skip_reasons,
        excluded_transfers=excluded_transfers,
        warnings=warnings,
        column_mapping=column_mapping,
    )
    profile = _build_profile(transactions, today or date.today())
    return LoadedData(transactions=transactions, report=report, profile=profile)


def _read_frame(path: Path) -> pd.DataFrame:
    if not path.is_file():
        raise DataLoadError(f"הקובץ לא נמצא: {path}")
    text = _read_text(path)
    if not text.strip():
        raise DataLoadError("הקובץ ריק.")
    try:
        frame = pd.read_csv(
            io.StringIO(text),
            dtype=str,
            keep_default_na=False,
            na_filter=False,
        )
    except pd.errors.ParserError as exc:
        raise DataLoadError("לא הצלחתי לקרוא את הטבלה בקובץ.") from exc
    frame.columns = [str(column) for column in frame.columns]
    if len(frame.columns) == 0:
        raise DataLoadError("הקובץ ריק.")
    return frame


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in _ENCODINGS:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise DataLoadError(
        "לא הצלחתי לקרוא את הקידוד של הקובץ. נסו לשמור אותו כ-UTF-8 או כ-Windows-1255."
    )


def _map_headers(columns: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    """Return (canonical name -> dataframe column, original header -> canonical name)."""
    canonical_to_column: dict[str, str] = {}
    column_mapping: dict[str, str] = {}
    unknown: list[str] = []
    for actual in columns:
        cleaned = actual.strip()
        canonical = _HEADER_ALIASES.get(cleaned.casefold())
        if canonical is None:
            unknown.append(cleaned or "(עמודה ריקה)")
            continue
        if canonical in canonical_to_column:
            raise DataLoadError(
                f"העמודה '{canonical}' מופיעה יותר מפעם אחת: "
                f"'{canonical_to_column[canonical].strip()}' וגם '{cleaned}'."
            )
        canonical_to_column[canonical] = actual
        column_mapping[cleaned] = canonical
    if unknown:
        names = ", ".join(unknown)
        raise DataLoadError(f"כותרת לא מזוהה: {names}.\n{_SUPPORTED_FORMATS}")
    if "amount" in canonical_to_column and (
        "debit" in canonical_to_column or "credit" in canonical_to_column
    ):
        raise DataLoadError(
            "עמודות סותרות: נמצאו גם עמודת סכום וגם עמודות חובה/זכות. "
            "יש להשתמש רק באחת מהשיטות.\n"
            f"{_SUPPORTED_FORMATS}"
        )
    missing: list[str] = []
    if "date" not in canonical_to_column:
        missing.append("תאריך (date או תאריך)")
    if "description" not in canonical_to_column:
        missing.append("תיאור (description, תיאור או פרטים)")
    if not any(name in canonical_to_column for name in ("amount", "debit", "credit")):
        missing.append("סכום (amount או סכום), או עמודות חובה/זכות")
    if missing:
        raise DataLoadError(
            "חסרות עמודות חובה: " + ", ".join(missing) + ".\n" + _SUPPORTED_FORMATS
        )
    return canonical_to_column, column_mapping


def _parse_row(
    row: pd.Series,
    columns: dict[str, str],
    next_id: int,
) -> tuple[_ParsedDate, Transaction]:
    parsed_date = _parse_date(_cell(row, columns, "date"))
    description = _clean_description(_cell(row, columns, "description"))
    amount, kind, refund = _amount_kind_refund(row, columns)
    category = _cell(row, columns, "category") if "category" in columns else ""
    if not category:
        category = _UNCLASSIFIED

    flags: list[str] = []
    if refund:
        flags.append("refund")
    if _is_transfer(description):
        flags.append("transfer")
    if "currency" in columns and _is_foreign(_cell(row, columns, "currency")):
        flags.append("foreign_currency")

    transaction = Transaction(
        id=next_id,
        date=parsed_date.value,
        description=description,
        amount=amount,
        category=category,
        kind=kind,
        flags=flags,
    )
    return parsed_date, transaction


def _amount_kind_refund(
    row: pd.Series,
    columns: dict[str, str],
) -> tuple[Decimal, str, bool]:
    """Return a positive amount, the kind, and whether the row is a refund.

    A minus sign is a refund only when the row is already known to be an expense.
    If the kind is missing, the sign itself decides income or expense, so it is not a refund.
    """
    explicit_kind = _explicit_kind(row, columns)
    if "amount" in columns:
        signed = _parse_amount(_cell(row, columns, "amount"))
        if signed == 0:
            raise _SkipRow("סכום חייב להיות גדול מאפס")
        if explicit_kind is not None:
            kind = explicit_kind
            refund = kind == "expense" and signed < 0
        elif signed < 0:
            kind = "expense"
            refund = False
        else:
            kind = "income"
            refund = False
        return _money(abs(signed)), kind, refund

    debit = _optional_amount(row, columns, "debit")
    credit = _optional_amount(row, columns, "credit")
    debit_used = debit is not None and debit != 0
    credit_used = credit is not None and credit != 0
    if debit is None and credit is None:
        raise _SkipRow("חסר סכום")
    if debit_used and credit_used:
        raise _SkipRow("גם חובה וגם זכות באותה שורה")
    if debit_used and debit is not None:
        number = debit
        default_kind = "expense"
    elif credit_used and credit is not None:
        number = credit
        default_kind = "income"
    else:
        raise _SkipRow("סכום חייב להיות גדול מאפס")
    kind = explicit_kind or default_kind
    refund = kind == "expense" and number < 0
    return _money(abs(number)), kind, refund


def _explicit_kind(row: pd.Series, columns: dict[str, str]) -> str | None:
    if "kind" not in columns:
        return None
    raw = _cell(row, columns, "kind").casefold()
    if not raw:
        return None
    kind = _KIND_VALUES.get(raw)
    if kind is None:
        raise _SkipRow("סוג לא מוכר")
    return kind


def _optional_amount(
    row: pd.Series,
    columns: dict[str, str],
    field: str,
) -> Decimal | None:
    if field not in columns:
        return None
    text = _cell(row, columns, field)
    if not text:
        return None
    return _parse_amount(text)


def _parse_amount(raw: str) -> Decimal:
    text = raw.strip().replace("₪", "").replace("\u00a0", "").replace(" ", "")
    if not text:
        raise _SkipRow("סכום לא תקין")
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1].strip()
    if text.endswith("-"):
        negative = True
        text = text[:-1].strip()
    if text.startswith("-"):
        negative = True
        text = text[1:].strip()
    if text.startswith("+"):
        text = text[1:].strip()
    text = text.replace(",", "")
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise _SkipRow("סכום לא תקין") from None
    if negative:
        value = -abs(value)
    return value


def _money(value: Decimal) -> Decimal:
    rounded = value.quantize(_MONEY, rounding=ROUND_HALF_UP)
    if rounded <= 0:
        raise _SkipRow("סכום חייב להיות גדול מאפס")
    return rounded


def _parse_date(raw: str) -> _ParsedDate:
    text = raw.strip()
    iso = _ISO_DATE.fullmatch(text)
    if iso is not None:
        try:
            parsed = date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        except ValueError:
            raise _SkipRow("תאריך לא תקין") from None
        return _ParsedDate(parsed, from_slash=False)
    slash = _SLASH_DATE.fullmatch(text)
    if slash is not None:
        day = int(slash.group(1))
        month = int(slash.group(2))
        year = int(slash.group(3))
        try:
            parsed = date(year, month, day)
        except ValueError:
            raise _SkipRow("תאריך לא תקין") from None
        return _ParsedDate(parsed, from_slash=True)
    raise _SkipRow("תאריך לא תקין")


def _clean_description(raw: str) -> str:
    kept = "".join(char for char in raw if unicodedata.category(char) != "Cc")
    return kept.strip()[:_DESCRIPTION_LIMIT]


def _is_transfer(description: str) -> bool:
    folded = description.casefold()
    return any(marker.casefold() in folded for marker in _TRANSFER_MARKERS)


def _is_foreign(raw: str) -> bool:
    text = raw.strip()
    if not text:
        return False
    return text.casefold() not in {item.casefold() for item in _ILS_VALUES}


def _cell(row: pd.Series, columns: dict[str, str], field: str) -> str:
    value = row[columns[field]]
    return "" if value is None else str(value).strip()


def _is_blank(row: pd.Series) -> bool:
    return all(str(value).strip() == "" for value in row.tolist())


def _build_profile(transactions: list[Transaction], today: date) -> DataProfile:
    if not transactions:
        return DataProfile(
            start_date=None,
            end_date=None,
            months=[],
            last_month=None,
            last_month_partial=False,
            categories=[],
            transaction_count=0,
            today=today,
        )
    dates = [item.date for item in transactions]
    start = min(dates)
    end = max(dates)
    months = sorted({item.strftime("%Y-%m") for item in dates})
    categories: list[str] = []
    seen: set[str] = set()
    for item in transactions:
        if item.category not in seen:
            seen.add(item.category)
            categories.append(item.category)
    return DataProfile(
        start_date=start,
        end_date=end,
        months=months,
        last_month=end.strftime("%Y-%m"),
        last_month_partial=end < _month_end(end),
        categories=categories,
        transaction_count=len(transactions),
        today=today,
    )


def _month_end(value: date) -> date:
    if value.month == 12:
        return date(value.year, 12, 31)
    return date(value.year, value.month + 1, 1) - timedelta(days=1)
