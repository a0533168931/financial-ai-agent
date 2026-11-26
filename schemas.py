"""Pydantic models for a loaded transaction file."""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class Transaction(BaseModel):
    """One normalized transaction. The amount is always positive."""

    id: int
    date: date
    description: str
    amount: Decimal
    category: str
    kind: Literal["income", "expense"]
    flags: list[str] = Field(default_factory=list)


class LoadReport(BaseModel):
    """What happened while reading the file."""

    rows_read: int
    rows_loaded: int
    rows_skipped: int
    skip_reasons: dict[str, int]
    excluded_transfers: int
    warnings: list[str]
    column_mapping: dict[str, str]

    def to_hebrew(self) -> str:
        """Format the report for the terminal."""
        if self.skip_reasons:
            reasons = ", ".join(
                f"{reason} ({count})" for reason, count in self.skip_reasons.items()
            )
        else:
            reasons = "אין"
        if self.warnings:
            warnings = "\n".join(f"- {warning}" for warning in self.warnings)
        else:
            warnings = "אין"
        return (
            "דוח טעינה\n"
            f"שורות שנקראו: {self.rows_read}\n"
            f"שורות שנטענו: {self.rows_loaded}\n"
            f"שורות שדולגו: {self.rows_skipped}\n"
            f"סיבות לדילוג: {reasons}\n"
            f"העברות שהוחרגו מהסיכומים: {self.excluded_transfers}\n"
            f"אזהרות:\n{warnings}"
        )


class DataProfile(BaseModel):
    """A short description of the loaded data, later added to the system prompt."""

    start_date: date | None
    end_date: date | None
    months: list[str]
    last_month: str | None
    last_month_partial: bool
    categories: list[str]
    transaction_count: int
    today: date

    def to_hebrew(self) -> str:
        """Format the profile in the shape the system prompt expects."""
        if self.start_date is None or self.end_date is None:
            period = "אין נתונים"
        else:
            period = f"{self.start_date.isoformat()} עד {self.end_date.isoformat()}"

        if not self.months:
            months_text = "אין"
        else:
            parts: list[str] = []
            for month in self.months:
                if month == self.last_month and self.last_month_partial:
                    parts.append(f"{month} (חלקי)")
                else:
                    parts.append(month)
            months_text = ", ".join(parts)

        if self.last_month is None:
            last_text = "אין"
        elif self.last_month_partial and self.end_date is not None:
            last_text = (
                f"{self.last_month} (חלקי: נתונים עד {self.end_date.isoformat()})"
            )
        else:
            last_text = self.last_month

        categories = ", ".join(self.categories) if self.categories else "אין"
        return (
            f"תקופת הנתונים: {period}\n"
            f"חודשים זמינים: {months_text}\n"
            f"החודש האחרון בקובץ: {last_text}\n"
            f"קטגוריות: {categories}\n"
            f"מספר עסקאות: {self.transaction_count}\n"
            f"תאריך היום: {self.today.isoformat()}"
        )
