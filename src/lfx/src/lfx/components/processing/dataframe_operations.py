from collections.abc import Callable
from typing import Any

import pandas as pd

from lfx.custom.custom_component.component import Component
from lfx.inputs import SortableListInput
from lfx.io import BoolInput, DataFrameInput, DropdownInput, IntInput, MessageTextInput, Output, StrInput
from lfx.log.logger import logger
from lfx.schema.dataframe import DataFrame


class DataFrameOperationsComponent(Component):
    display_name = "Table Operations"
    description = "Perform various operations on a Table."
    documentation: str = "https://docs.langflow.org/dataframe-operations"
    icon = "table"
    name = "DataFrameOperations"
    legacy = True
    replacement = ["processing.Operations"]
    metadata = {
        "keywords": [
            "dataframe",
            "dataframe operations",
            "table",
            "table operations",
            "filter",
            "sort",
            "merge",
            "concatenate",
            "drop column",
            "rename column",
            "add column",
            "select columns",
            "replace value",
            "drop duplicates",
        ],
    }

    OPERATION_CHOICES = [
        "Add Column",
        "Concatenate",
        "Drop Column",
        "Filter",
        "Head",
        "Merge",
        "Rename Column",
        "Replace Value",
        "Select Columns",
        "Sort",
        "Tail",
        "Drop Duplicates",
    ]

    inputs = [
        DataFrameInput(
            name="df",
            display_name="Table",
            info="The input DataFrame to operate on. Connect multiple DataFrames for merge or concatenate operations.",
            required=True,
            is_list=True,
        ),
        SortableListInput(
            name="operation",
            display_name="Operation",
            placeholder="Select Operation",
            info="Select the DataFrame operation to perform.",
            options=[
                {"name": "Add Column", "icon": "plus"},
                {"name": "Concatenate", "icon": "combine"},
                {"name": "Drop Column", "icon": "minus"},
                {"name": "Filter", "icon": "filter"},
                {"name": "Head", "icon": "arrow-up"},
                {"name": "Merge", "icon": "merge"},
                {"name": "Rename Column", "icon": "pencil"},
                {"name": "Replace Value", "icon": "replace"},
                {"name": "Select Columns", "icon": "columns"},
                {"name": "Sort", "icon": "arrow-up-down"},
                {"name": "Tail", "icon": "arrow-down"},
                {"name": "Drop Duplicates", "icon": "copy-x"},
            ],
            real_time_refresh=True,
            limit=1,
        ),
        StrInput(
            name="column_name",
            display_name="Column Name",
            info="The column name to use for the operation.",
            dynamic=True,
            show=False,
        ),
        MessageTextInput(
            name="filter_value",
            display_name="Filter Value",
            info="The value to filter rows by.",
            dynamic=True,
            show=False,
        ),
        DropdownInput(
            name="filter_operator",
            display_name="Filter Operator",
            options=[
                "equals",
                "not equals",
                "contains",
                "not contains",
                "starts with",
                "ends with",
                "greater than",
                "less than",
            ],
            value="equals",
            info="The operator to apply for filtering rows.",
            advanced=False,
            dynamic=True,
            show=False,
        ),
        BoolInput(
            name="ascending",
            display_name="Sort Ascending",
            info="Whether to sort in ascending order.",
            dynamic=True,
            show=False,
            value=True,
        ),
        StrInput(
            name="new_column_name",
            display_name="New Column Name",
            info="The new column name when renaming or adding a column.",
            dynamic=True,
            show=False,
        ),
        MessageTextInput(
            name="new_column_value",
            display_name="New Column Value",
            info="The value to populate the new column with.",
            dynamic=True,
            show=False,
        ),
        StrInput(
            name="columns_to_select",
            display_name="Columns to Select",
            dynamic=True,
            is_list=True,
            show=False,
        ),
        IntInput(
            name="num_rows",
            display_name="Number of Rows",
            info="Number of rows to return (for head/tail).",
            dynamic=True,
            show=False,
            value=5,
        ),
        MessageTextInput(
            name="replace_value",
            display_name="Value to Replace",
            info="The value to replace in the column.",
            dynamic=True,
            show=False,
        ),
        MessageTextInput(
            name="replacement_value",
            display_name="Replacement Value",
            info="The value to replace with.",
            dynamic=True,
            show=False,
        ),
        DataFrameInput(
            name="left_dataframe",
            display_name="Left Table",
            info="The left (primary) DataFrame for merge operations. "
            "In a left merge, all rows from this table are preserved.",
            dynamic=True,
            show=False,
        ),
        DataFrameInput(
            name="right_dataframe",
            display_name="Right Table",
            info="The right (secondary) DataFrame for merge operations. "
            "In a right merge, all rows from this table are preserved.",
            dynamic=True,
            show=False,
        ),
        StrInput(
            name="merge_on_column",
            display_name="Merge On Column",
            info="The column name to merge DataFrames on. Must exist in both DataFrames.",
            dynamic=True,
            show=False,
        ),
        DropdownInput(
            name="merge_how",
            display_name="Merge Type",
            options=["inner", "outer", "left", "right"],
            value="inner",
            info="Type of merge: inner (intersection), outer (union), left, or right.",
            dynamic=True,
            show=False,
        ),
    ]

    outputs = [
        Output(
            display_name="Table",
            name="output",
            method="perform_operation",
            info="The resulting DataFrame after the operation.",
        )
    ]

    def update_build_config(self, build_config, field_value, field_name=None):
        dynamic_fields = [
            "column_name",
            "filter_value",
            "filter_operator",
            "ascending",
            "new_column_name",
            "new_column_value",
            "columns_to_select",
            "num_rows",
            "replace_value",
            "replacement_value",
            "left_dataframe",
            "right_dataframe",
            "merge_on_column",
            "merge_how",
        ]
        for field in dynamic_fields:
            build_config[field]["show"] = False

        if field_name == "operation":
            # Handle SortableListInput format
            if isinstance(field_value, list):
                operation_name = field_value[0].get("name", "") if field_value else ""
            else:
                operation_name = field_value or ""

            # If no operation selected, all dynamic fields stay hidden (already set to False above)
            if not operation_name:
                return build_config

            if operation_name == "Filter":
                build_config["column_name"]["show"] = True
                build_config["filter_value"]["show"] = True
                build_config["filter_operator"]["show"] = True
            elif operation_name == "Sort":
                build_config["column_name"]["show"] = True
                build_config["ascending"]["show"] = True
            elif operation_name == "Drop Column":
                build_config["column_name"]["show"] = True
            elif operation_name == "Rename Column":
                build_config["column_name"]["show"] = True
                build_config["new_column_name"]["show"] = True
            elif operation_name == "Add Column":
                build_config["new_column_name"]["show"] = True
                build_config["new_column_value"]["show"] = True
            elif operation_name == "Select Columns":
                build_config["columns_to_select"]["show"] = True
            elif operation_name in {"Head", "Tail"}:
                build_config["num_rows"]["show"] = True
            elif operation_name == "Replace Value":
                build_config["column_name"]["show"] = True
                build_config["replace_value"]["show"] = True
                build_config["replacement_value"]["show"] = True
            elif operation_name == "Drop Duplicates":
                build_config["column_name"]["show"] = True
            elif operation_name == "Merge":
                build_config["left_dataframe"]["show"] = True
                build_config["right_dataframe"]["show"] = True
                build_config["merge_on_column"]["show"] = True
                build_config["merge_how"]["show"] = True

        return build_config

    def _get_primary_dataframe(self) -> DataFrame:
        """Get the first DataFrame from input (handles both single and list inputs)."""
        if isinstance(self.df, list):
            return self.df[0].copy() if self.df else DataFrame()
        return self.df.copy()

    def perform_operation(self) -> DataFrame:
        # Handle SortableListInput format for operation (also supports legacy string format)
        operation_input = getattr(self, "operation", [])
        if isinstance(operation_input, list):
            op = operation_input[0].get("name", "") if operation_input else ""
        else:
            op = operation_input or ""

        # Merge and Concatenate use their own inputs, not the primary df
        if op == "Merge":
            return self.merge_dataframes()
        if op == "Concatenate":
            return self.concatenate_dataframes()

        df_copy = self._get_primary_dataframe()

        # If no operation selected, return original DataFrame
        if not op:
            return df_copy

        if op == "Filter":
            return self.filter_rows_by_value(df_copy)
        if op == "Sort":
            return self.sort_by_column(df_copy)
        if op == "Drop Column":
            return self.drop_column(df_copy)
        if op == "Rename Column":
            return self.rename_column(df_copy)
        if op == "Add Column":
            return self.add_column(df_copy)
        if op == "Select Columns":
            return self.select_columns(df_copy)
        if op == "Head":
            return self.head(df_copy)
        if op == "Tail":
            return self.tail(df_copy)
        if op == "Replace Value":
            return self.replace_values(df_copy)
        if op == "Drop Duplicates":
            return self.drop_duplicates(df_copy)
        msg = f"Unsupported operation: {op}"
        logger.error(msg)
        raise ValueError(msg)

    @staticmethod
    def _comparable_filter_value(column: pd.Series, filter_value: Any) -> Any:
        """Convert a text input to match a numeric or boolean column.

        Filter and Replace Value inputs arrive as text, and ``30 == "30"`` never matches in pandas.
        A blank input stays text: ``pd.to_numeric("")`` is NaN, which would match missing cells.
        Boolean columns accept only the true/false spellings, ignoring case and surrounding whitespace.
        A missing cell leaves a CSV boolean column as ``object``, so booleans are detected from the values.
        """
        if filter_value in (None, ""):
            return filter_value
        if isinstance(filter_value, str) and pd.api.types.infer_dtype(column, skipna=True) == "boolean":
            boolean_value = filter_value.strip().lower()
            if boolean_value in ("true", "false"):
                return boolean_value == "true"
        if pd.api.types.is_numeric_dtype(column) and not pd.api.types.is_bool_dtype(column):
            try:
                return pd.to_numeric(filter_value)
            except (ValueError, TypeError):
                return filter_value
        return filter_value

    @staticmethod
    def _order_mask(column: pd.Series, filter_value: Any, compare: Callable[[pd.Series, Any], pd.Series]) -> pd.Series:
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
        is_number = pd.to_numeric(text, errors="coerce").notna().to_numpy()
        mask = compare(text, str(filter_value)) & text.str.match(r"\d{4}-\d{2}")
        # Convert only the number cells: one text cell would turn large integers into rounded floats.
        mask[is_number] = compare(pd.to_numeric(text[is_number], errors="coerce"), number).to_numpy()
        return mask

    def filter_rows_by_value(self, df: DataFrame) -> DataFrame:
        column = df[self.column_name]
        filter_value = self.filter_value

        # Handle regular DropdownInput format (just a string value)
        operator = getattr(self, "filter_operator", "equals")  # Default to equals for backward compatibility

        if operator == "equals":
            mask = column == self._comparable_filter_value(column, filter_value)
        elif operator == "not equals":
            mask = column != self._comparable_filter_value(column, filter_value)
        elif operator == "contains":
            mask = column.astype(str).str.contains(str(filter_value), na=False, regex=False)
        elif operator == "not contains":
            mask = ~column.astype(str).str.contains(str(filter_value), na=False, regex=False)
        elif operator == "starts with":
            mask = column.astype(str).str.startswith(str(filter_value), na=False)
        elif operator == "ends with":
            mask = column.astype(str).str.endswith(str(filter_value), na=False)
        elif operator == "greater than":
            mask = self._order_mask(column, filter_value, pd.Series.gt)
        elif operator == "less than":
            mask = self._order_mask(column, filter_value, pd.Series.lt)
        else:
            mask = column == self._comparable_filter_value(column, filter_value)  # Fallback to equals

        return DataFrame(df[mask])

    def sort_by_column(self, df: DataFrame) -> DataFrame:
        return DataFrame(df.sort_values(by=self.column_name, ascending=self.ascending))

    def drop_column(self, df: DataFrame) -> DataFrame:
        return DataFrame(df.drop(columns=[self.column_name]))

    def rename_column(self, df: DataFrame) -> DataFrame:
        return DataFrame(df.rename(columns={self.column_name: self.new_column_name}))

    def add_column(self, df: DataFrame) -> DataFrame:
        df[self.new_column_name] = [self.new_column_value] * len(df)
        return DataFrame(df)

    def select_columns(self, df: DataFrame) -> DataFrame:
        columns = [col.strip() for col in self.columns_to_select]
        return DataFrame(df[columns])

    def head(self, df: DataFrame) -> DataFrame:
        return DataFrame(df.head(self.num_rows))

    def tail(self, df: DataFrame) -> DataFrame:
        return DataFrame(df.tail(self.num_rows))

    def replace_values(self, df: DataFrame) -> DataFrame:
        column = df[self.column_name]
        replace_val = self._comparable_filter_value(column, self.replace_value)
        replacement_val = self._comparable_filter_value(column, self.replacement_value)
        try:
            result = column.replace(replace_val, replacement_val)
        except TypeError:
            if not (
                isinstance(column.dtype, pd.api.extensions.ExtensionDtype)
                and pd.api.types.is_integer_dtype(column.dtype)
            ):
                raise
            # Nullable integers reject fractional/text replacements instead of widening like NumPy columns.
            widened = column.astype("Float64" if pd.api.types.is_float(replacement_val) else object)
            # A float cannot represent every Int64 value. Preserve unrelated large integers exactly.
            if not widened.astype(object).equals(column.astype(object)):
                widened = column.astype(object)
            result = widened.mask(column.eq(replace_val).fillna(value=False), replacement_val)
        df[self.column_name] = result
        return DataFrame(df)

    def drop_duplicates(self, df: DataFrame) -> DataFrame:
        return DataFrame(df.drop_duplicates(subset=self.column_name))

    def concatenate_dataframes(self) -> DataFrame:
        """Concatenate multiple DataFrames vertically (stack rows)."""
        if not isinstance(self.df, list) or len(self.df) == 0:
            return self.df.copy() if self.df is not None else DataFrame()

        # If only one DataFrame, return it
        if len(self.df) == 1:
            return self.df[0].copy()

        # Concatenate all DataFrames vertically
        concatenated = pd.concat(self.df, ignore_index=True)
        return DataFrame(concatenated)

    def merge_dataframes(self) -> DataFrame:
        """Merge two DataFrames based on a common column (join operation).

        Uses explicit left_dataframe and right_dataframe inputs to give the user
        deterministic control over which DataFrame is primary (left) and which
        is secondary (right) in the merge.
        """
        left_df = getattr(self, "left_dataframe", None)
        right_df = getattr(self, "right_dataframe", None)

        if left_df is None:
            return DataFrame()

        if right_df is None:
            return left_df.copy()

        df_left = left_df.copy()
        df_right = right_df.copy()

        merge_on = getattr(self, "merge_on_column", None)
        merge_how = getattr(self, "merge_how", "inner")

        # Track only columns created by this merge, without colliding with input names.
        right_columns = {}
        used_columns = set(df_left.columns) | set(df_right.columns)
        for col in df_left.columns.intersection(df_right.columns):
            if merge_on and col == merge_on:
                continue
            right_col = f"{col}_right"
            while right_col in used_columns:
                right_col += "_right"
            right_columns[col] = right_col
            used_columns.add(right_col)
        df_right = df_right.rename(columns=right_columns)

        if merge_on:
            if merge_on not in df_left.columns:
                msg = f"Column '{merge_on}' not found in left DataFrame. Available: {list(df_left.columns)}"
                raise ValueError(msg)
            if merge_on not in df_right.columns:
                msg = f"Column '{merge_on}' not found in right DataFrame. Available: {list(df_right.columns)}"
                raise ValueError(msg)

            merged = df_left.merge(df_right, on=merge_on, how=merge_how)
        else:
            merged = df_left.merge(df_right, left_index=True, right_index=True, how=merge_how)

        # Combine duplicate columns: use left value if exists, otherwise right value
        cols_to_drop = []
        for col, right_col in right_columns.items():
            merged[col] = merged[col].combine_first(merged[right_col])
            cols_to_drop.append(right_col)

        if cols_to_drop:
            merged = merged.drop(columns=cols_to_drop)

        return DataFrame(merged)
