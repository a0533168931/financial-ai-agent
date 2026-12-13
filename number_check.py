"""Check that the numbers in a final answer came from the tools.

This is a safety net, not a proof of correctness (SPEC.md 18.1). It catches
invented numbers and counts, and numbers attached to the wrong category, month,
kind (income or expenses) or direction. The context checks are in fact_check.py.
The real accuracy test is the eval set.
"""

import json
import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from typing import Any

from fact_check import collect_facts, context_problems

# Allowed rounding, by the number of decimals the answer shows: 8,450 may stand
# for 8,450.50, but 1,001.50 may not stand for 1,001.10.
TOLERANCE = {0: Decimal("0.5"), 1: Decimal("0.1")}
FINE_TOLERANCE = Decimal("0.01")
_DATES = re.compile(r"\b\d{4}-\d{2}(?:-\d{2})?\b|\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b")
_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")
_COUNT = re.compile(r"(?<![\d,.\-])(\d{1,2})\s+(?:עסקאות|חיובים|חריגות)")
_DENIAL = re.compile(r"(?<![א-ת])(?:ו|ש)?(?:לא|אין|אינ[א-ת]*)(?![א-ת])")
_SENTENCE = re.compile(r"(?<!\d)[.!?](?!\d)|\n|;")


def numbers_in_text(text: str) -> list[tuple[str, Decimal]]:
    """Numbers a reader would see, as (as written, value). Dates, years and
    small whole numbers (counts, ordinals) are left out, as the spec says,
    unless they are clearly money or a percentage."""
    found: list[tuple[str, Decimal]] = []
    text = _DATES.sub(" ", text)
    for match in _NUMBER.finditer(text):
        token = match.group()
        try:
            value = Decimal(token.replace(",", ""))
        except InvalidOperation:
            continue
        whole = "." not in token
        is_amount = bool(
            re.match(r"\s?\**\s?(?:₪|ש\"ח|%)", text[match.end():]) or re.search(r"₪\s?$", text[:match.start()])
        )
        if value == 0:
            continue
        if whole and value < 10 and not is_amount:
            continue
        if whole and "," not in token and 1900 <= value <= 2100 and not is_amount:
            continue
        found.append((token, value))
    return found


def collect_numbers(value: Any) -> set[Decimal]:
    """Every number inside a tool result: numeric fields and numbers in strings."""
    numbers: set[Decimal] = set()
    if isinstance(value, bool) or value is None:
        return numbers
    if isinstance(value, (int, float)):
        numbers.add(Decimal(str(value)))
    elif isinstance(value, str):
        numbers.update(number for _, number in numbers_in_text(value))
        try:
            numbers.add(Decimal(value))
        except InvalidOperation:
            pass
    elif isinstance(value, dict):
        for item in value.values():
            numbers |= collect_numbers(item)
    elif isinstance(value, list):
        for item in value:
            numbers |= collect_numbers(item)
    return {abs(number) for number in numbers}


def collect_category_pairs(value: Any, pairs: dict[str, set[Decimal]] | None = None) -> dict[str, set[Decimal]]:
    """category -> numbers that appeared in the same result object as that category."""
    pairs = {} if pairs is None else pairs
    if isinstance(value, dict):
        category = value.get("category")
        if isinstance(category, str):
            pairs.setdefault(category, set()).update(collect_numbers(value))
        for item in value.values():
            collect_category_pairs(item, pairs)
    elif isinstance(value, list):
        for item in value:
            collect_category_pairs(item, pairs)
    return pairs


def _close(token: str, value: Decimal, candidate: Decimal) -> bool:
    decimals = len(token.partition(".")[2])
    return abs(value - candidate) <= TOLERANCE.get(decimals, FINE_TOLERANCE)


def _matches(token: str, value: Decimal, allowed: Iterable[Decimal]) -> bool:
    return any(_close(token, value, candidate) for candidate in allowed)


def collect_counts(value: Any) -> set[int]:
    """Counts a tool result supports: whole-number fields (not ids) and list lengths."""
    counts: set[int] = set()
    if isinstance(value, dict):
        for name, item in value.items():
            if isinstance(item, int) and not isinstance(item, bool) and name != "id":
                counts.add(item)
            counts |= collect_counts(item)
    elif isinstance(value, list):
        counts.add(len(value))
        for item in value:
            counts |= collect_counts(item)
    elif isinstance(value, str):
        counts |= {int(number) for number in _COUNT.findall(value)}
    return counts


def find_problems(
    answer: str, tool_results: list[str], profile_text: str = "", question: str = ""
) -> list[str]:
    """Return a Hebrew description of every number that could not be verified.

    A number from the user's question may be repeated only in a sentence that
    denies it ("there is no expense of 9,000"), not in one that accepts it.
    """
    parsed: list[Any] = []
    for content in tool_results:
        try:
            parsed.append(json.loads(content))
        except (json.JSONDecodeError, TypeError):
            continue
    profile_numbers = {n for _, n in numbers_in_text(profile_text)}
    allowed = collect_numbers(parsed) | profile_numbers
    pairs = collect_category_pairs(parsed)
    facts = collect_facts(parsed)
    counts = collect_counts(parsed) | {int(n) for n in profile_numbers if n == n.to_integral_value()}

    problems: list[str] = []
    asked = {n for _, n in numbers_in_text(question)}
    for sentence in _SENTENCE.split(answer):
        denied = asked if _DENIAL.search(sentence) else set()
        for token, value in numbers_in_text(sentence):
            if not _matches(token, value, allowed) and value not in denied and token not in problems:
                problems.append(token)

    # With no tool results there is nothing to count, so any count is suspicious.
    for match in _COUNT.finditer(answer):
        if int(match.group(1)) not in counts and match.group(1) not in problems:
            problems.append(match.group())

    for sentence in _SENTENCE.split(answer):
        for problem in context_problems(sentence, facts, numbers_in_text, _close, profile_numbers):
            if problem not in problems:
                problems.append(problem)
        named = [category for category in pairs if category in sentence]
        if len(named) != 1:
            continue
        own = pairs[named[0]]
        others = set().union(*(numbers for name, numbers in pairs.items() if name != named[0]))
        for token, value in numbers_in_text(sentence):
            if _matches(token, value, own) or not _matches(token, value, others):
                continue
            problem = f"{token} ליד {named[0]} (המספר שייך לקטגוריה אחרת)"
            if problem not in problems:
                problems.append(problem)
    return problems
