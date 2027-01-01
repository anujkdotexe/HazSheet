"""Is the date an agent read really the printed one, and does the file settle its day and month order?"""

from __future__ import annotations

import re
from typing import Any

from .words import Words

_DIGITS_RE = re.compile(r"\d+")
_WORD_RE = re.compile(r"[^\W\d_]+")
_NUMERIC_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})([./-])(\d{1,2})\2(\d{4}|\d{2})(?!\d)")
MONTH_FIRST, DAY_FIRST = "month first", "day first"


def _named_month(printed: str, words: Words) -> int | None:
    return next((words.months[w] for w in _WORD_RE.findall(printed.casefold()) if w in words.months), None)


def parts_are_printed(item: dict[str, Any], words: Words) -> bool:
    """True when the day, month and year the agent gives are the ones in the printed text."""
    printed = str(item.get("as_written") or "")
    day, month, year = item.get("day"), item.get("month"), item.get("year")
    numbers = [int(n) for n in _DIGITS_RE.findall(printed)]
    if year is None:
        return False
    wanted = year if year in numbers else year % 100
    if wanted not in numbers:
        return False
    numbers.remove(wanted)
    named = _named_month(printed, words)
    if named is not None:
        if month != named:
            return False
    elif month is not None:
        if month not in numbers:
            return False
        numbers.remove(month)
    if day is not None:
        return day in numbers and month is not None
    return named is not None or not numbers  # a printed day must not be left out


def two_digit_year(item: dict[str, Any]) -> bool:
    """True when the century was supplied, not printed."""
    year = item.get("year")
    return year is not None and str(year) not in str(item.get("as_written") or "")


def _file_orders(texts: list[str]) -> set[str]:
    """The orders shown by dates in the file that can be read one way only."""
    orders: set[str] = set()
    for text in texts:
        for first, _, second, _ in _NUMERIC_DATE_RE.findall(text):
            a, b = int(first), int(second)
            if a > 12 >= b:
                orders.add(DAY_FIRST)
            elif b > 12 >= a:
                orders.add(MONTH_FIRST)
    return orders


def unsettled_order(item: dict[str, Any], jurisdiction: str, page_texts: list[str], words: Words) -> str | None:
    """Why the day and month order of the date cannot be taken as settled, or None when it can."""
    printed = str(item.get("as_written") or "")
    match = _NUMERIC_DATE_RE.search(printed)
    if match is None or _named_month(printed, words) is not None:
        return None
    first, second = int(match[1]), int(match[3])
    if first > 12 or second > 12 or first == second:
        return None
    chosen = MONTH_FIRST if item.get("month") == first else DAY_FIRST
    orders = _file_orders(page_texts)
    country = jurisdiction.casefold()
    habit = MONTH_FIRST if country in words.month_first else DAY_FIRST if country in words.day_first else None
    if len(orders) > 1:
        return "the file's own dates use both day and month orders"
    settled = next(iter(orders), None) or habit
    if settled is None:
        return "nothing in the file or its country settles the day and month order"
    if settled != chosen:
        return f"the file or its country writes {settled}, the date was read {chosen}"
    return None
