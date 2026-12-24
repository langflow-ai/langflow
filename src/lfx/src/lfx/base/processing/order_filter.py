from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any

import pandas as pd

# A whole cell in ISO 8601 date form, with an optional time, so a range such as 1000-1500 is not a date.
ISO_DATE = (
    r"\d{4}-(?:0[1-9]|1[0-2])"
    r"(?:-(?:0[1-9]|[12]\d|3[01])(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}(?::?\d{2})?)?)?)?"
)


def _exact_number(text: str) -> Decimal | None:
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return None if number.is_nan() else number


def order_mask(column: pd.Series, filter_value: Any, compare: Callable[[pd.Series, Any], pd.Series]) -> pd.Series:
    """Compare cells with a greater than or less than filter value.

    When the filter value is a number, cells that hold a number compare as numbers, even in a column that is
    not numeric, because ``"10" > "6"`` is False as text. Other cells do not match, except ISO dates: they
    sort as text, so a year filters them.
    """
    try:
        number = pd.to_numeric(filter_value)
    except (ValueError, TypeError):
        return compare(column.astype(str), str(filter_value))
    try:
        return compare(column, number)
    except (ValueError, TypeError):
        text = column.astype(str)
    mask = compare(text, str(filter_value)) & text.str.fullmatch(ISO_DATE)
    # Decimal keeps every digit: as floats, 9007199254740993 next to 0.5 rounds down to 9007199254740992.
    numbers = text.map(_exact_number)
    is_number = numbers.notna().to_numpy()
    threshold = _exact_number(str(filter_value))
    mask[is_number] = False if threshold is None else compare(numbers[is_number], threshold).to_numpy()
    return mask
