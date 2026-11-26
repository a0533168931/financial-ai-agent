"""Check that the numbers in a final answer came from the tools.

This is an existence check, not a proof of correctness (SPEC.md 18.1): it
catches invented numbers, and numbers attached to the wrong category in the
same sentence. The real accuracy test is the eval set.
"""

import json
import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from typing import Any

TOLERANCE = Decimal("0.5")
_DATES = re.compile(r"\b\d{4}-\d{2}(?:-\d{2})?\b|\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b")
_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")
_SENTENCE = re.compile(r"(?<!\d)[.!?](?!\d)|\n|;")


def numbers_in_text(text: str) -> list[tuple[str, Decimal]]:
    """Numbers a reader would see, as (as written, value). Dates, years and
    small whole numbers (counts, ordinals) are left out, as the spec says."""
    found: list[tuple[str, Decimal]] = []
    for match in _NUMBER.finditer(_DATES.sub(" ", text)):
        token = match.group()
        try:
            value = Decimal(token.replace(",", ""))
        except InvalidOperation:
            continue
        whole = "." not in token
        if whole and value < 10:
            continue
        if whole and "," not in token and 1900 <= value <= 2100:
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


def _matches(value: Decimal, allowed: Iterable[Decimal]) -> bool:
    return any(abs(value - candidate) <= TOLERANCE for candidate in allowed)


def find_problems(answer: str, tool_results: list[str], profile_text: str = "") -> list[str]:
    """Return a Hebrew description of every number that could not be verified."""
    parsed: list[Any] = []
    for content in tool_results:
        try:
            parsed.append(json.loads(content))
        except (json.JSONDecodeError, TypeError):
            continue
    allowed = collect_numbers(parsed) | {n for _, n in numbers_in_text(profile_text)}
    pairs = collect_category_pairs(parsed)

    problems: list[str] = []
    for token, value in numbers_in_text(answer):
        if not _matches(value, allowed) and token not in problems:
            problems.append(token)

    for sentence in _SENTENCE.split(answer):
        named = [category for category in pairs if category in sentence]
        if len(named) != 1:
            continue
        own = pairs[named[0]]
        others = set().union(*(numbers for name, numbers in pairs.items() if name != named[0]))
        for token, value in numbers_in_text(sentence):
            if _matches(value, own) or not _matches(value, others):
                continue
            problem = f"{token} ליד {named[0]} (המספר שייך לקטגוריה אחרת)"
            if problem not in problems:
                problems.append(problem)
    return problems
