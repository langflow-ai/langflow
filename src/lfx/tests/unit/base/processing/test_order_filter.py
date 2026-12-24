from decimal import Decimal

import pandas as pd
import pytest
from lfx.base.processing.order_filter import order_mask


def _matches(cells: list, value: object, compare) -> list:
    column = pd.Series(cells)
    return column[order_mask(column, value, compare).to_numpy()].tolist()


@pytest.mark.parametrize(
    ("cells", "value", "greater", "less"),
    [
        (["10", "9", "5", "TBD"], "6", ["10", "9"], ["5"]),
        (["9007199254740993", "0.5", "TBD"], "9007199254740992", ["9007199254740993"], ["0.5"]),
        (["18446744073709551616", "5", "nan"], "6", ["18446744073709551616"], ["5"]),
        (
            ["2023-12-31 23:59:59+00:00", "2024-05-01T10:30:00", "2024-05"],
            "2024",
            ["2024-05-01T10:30:00", "2024-05"],
            ["2023-12-31 23:59:59+00:00"],
        ),
        (["5", "1000-1500", "2024-13"], "6", [], ["5"]),
        ([10, 9, 5], "6", [10, 9], [5]),
        ([Decimal(10), Decimal(5)], 6, [Decimal(10)], [Decimal(5)]),
        (["Ann", "Mike", "Zed"], "M", ["Mike", "Zed"], ["Ann"]),
    ],
    ids=[
        "text-numbers",
        "big-integer-next-to-fraction",
        "over-64-bits-and-nan",
        "iso-date-times-by-year",
        "number-range-and-bad-month",
        "numeric-column",
        "decimal-column",
        "text-filter",
    ],
)
def test_should_order_number_cells_as_numbers_when_the_column_is_not_numeric(cells, value, greater, less):
    assert _matches(cells, value, pd.Series.gt) == greater
    assert _matches(cells, value, pd.Series.lt) == less


def test_should_match_no_number_cell_when_the_filter_value_has_no_exact_number():
    assert _matches(["10", "5", "TBD"], value=True, compare=pd.Series.gt) == []


def test_should_keep_positions_when_row_labels_repeat():
    column = pd.Series(["10", "TBD", "5"], index=[0, 0, 1])
    assert order_mask(column, "6", pd.Series.gt).tolist() == [True, False, False]
