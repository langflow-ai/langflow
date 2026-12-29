"""Table class for lfx package - pandas DataFrame subclass for Langflow data structures.

This module provides the Table class (formerly DataFrame) as the base type for tabular data in Langflow.
DataFrame is maintained as an alias for backwards compatibility.
"""

from collections.abc import Iterator
from typing import TYPE_CHECKING, cast

import pandas as pd
from langchain_core.documents import Document
from pandas import DataFrame as pandas_DataFrame

from lfx.schema.data import Data

if TYPE_CHECKING:
    from lfx.schema.message import Message


def _is_nan_string_dtype(dtype: object) -> bool:
    """Return whether ``dtype`` is the string dtype that pandas 3 infers, which stores None as NaN."""
    return isinstance(dtype, pd.StringDtype) and dtype.na_value is not pd.NA


def _missing_to_none(df: pd.DataFrame, positions: list[int]) -> pd.DataFrame:
    """Return ``df`` with None in the missing cells of the columns at ``positions``; the input is not changed."""
    incomplete = [idx for idx in positions if df.iloc[:, idx].isna().any()]
    if not incomplete:
        return df
    # A Table copies itself through its own constructor, which loses the rows on pandas before 2.2.
    result = pd.DataFrame(df, copy=True)
    for idx in incomplete:
        col = result.iloc[:, idx]
        result.isetitem(idx, col.astype(object).where(col.notna(), None))
    return result


def dataframe_to_records(df: pd.DataFrame) -> list[dict]:
    """Convert DataFrame rows to dicts while preserving None for missing string cells across pandas 2 and 3."""
    string_cols = [idx for idx, dtype in enumerate(df.dtypes) if isinstance(dtype, pd.StringDtype)]
    return _missing_to_none(df, string_cols).to_dict(orient="records")


def restore_missing_strings(df: pd.DataFrame) -> pd.DataFrame:
    """Put None back in the text cells that pandas 3 stores as NaN.

    pandas 3 infers a string dtype for text columns and turns None into NaN, so code that renders cells
    writes "nan" where pandas 2 writes "None" or a blank. Call this before rendering. The frame is
    returned as is when there is nothing to restore, which is always the case for frames that pandas 2 infers.
    """
    return _missing_to_none(df, [idx for idx, dtype in enumerate(df.dtypes) if _is_nan_string_dtype(dtype)])


def iter_row_dicts(df: pd.DataFrame) -> Iterator[dict]:
    """Yield each row as ``iterrows`` does, but keep None in the text cells.

    pandas 3 also infers a string dtype for a row of text, which turns None into NaN again. The cells of such a
    row are used as they are. Other rows keep the ``iterrows`` conversion, for example to ``Timedelta``.
    """
    df = restore_missing_strings(df)
    for cells, (_, row) in zip(df.to_numpy(), df.iterrows(), strict=True):
        yield dict(zip(df.columns, cells, strict=True)) if _is_nan_string_dtype(row.dtype) else row.to_dict()


def column_to_text(column: pd.Series) -> pd.Series:
    """Convert every cell to ``str``, including missing ones.

    ``astype(str)`` gives "None", "nan" or "NaT" for a missing cell in pandas 2, but leaves it missing in
    pandas 3, where it then fails text comparisons and reaches callers as a float.
    """
    text = column.astype(str)
    missing = text.isna()
    if not missing.any():
        return text
    placeholders = column.astype(object)
    if _is_nan_string_dtype(column.dtype):
        placeholders = placeholders.where(column.notna(), None)
    return text.astype(object).where(~missing, placeholders.map(str))


def _normalize_explicit_columns(kwargs: dict) -> None:
    if "columns" in kwargs and kwargs["columns"] is not None and not isinstance(kwargs["columns"], pd.Index):
        explicit_cols = list(kwargs["columns"])
        if any(col is None for col in explicit_cols):
            kwargs["columns"] = pd.Index(explicit_cols, dtype=object)
        else:
            kwargs["columns"] = explicit_cols


class Table(pandas_DataFrame):
    """A pandas DataFrame subclass specialized for handling collections of JSON objects.

    This is the base type for Langflow tabular data structures, replacing the legacy DataFrame class.
    DataFrame is maintained as an alias for backwards compatibility.

    This class extends pandas.DataFrame to provide seamless integration between
    Langflow's JSON objects and pandas' powerful data manipulation capabilities.

    Args:
        data: Input data in various formats:
            - List[Data]: List of Data/JSON objects
            - List[Dict]: List of dictionaries
            - Dict: Dictionary of arrays/lists
            - pandas.DataFrame: Existing DataFrame
            - Any format supported by pandas.DataFrame
        **kwargs: Additional arguments passed to pandas.DataFrame constructor

    Examples:
        >>> # From Data objects
        >>> dataset = Table([Data(data={"name": "John"}), Data(data={"name": "Jane"})])

        >>> # From dictionaries
        >>> dataset = Table([{"name": "John"}, {"name": "Jane"}])

        >>> # From dictionary of lists
        >>> dataset = Table({"name": ["John", "Jane"], "age": [30, 25]})
    """

    _metadata = ["_text_key", "_default_value"]

    def __init__(
        self,
        data: list[dict] | list[Data] | pd.DataFrame | None = None,
        text_key: str = "text",
        default_value: str = "",
        **kwargs,
    ):
        # Normalize explicit column lists before DataFrame construction so pandas 3
        # string inference does not coerce None column labels into NaN.
        _normalize_explicit_columns(kwargs)

        # Initialize pandas DataFrame first without data
        super().__init__(**kwargs)  # Removed data parameter

        # Store attributes as private members to avoid conflicts with pandas
        self._text_key = text_key
        self._default_value = default_value

        if data is None:
            return

        if isinstance(data, list):
            if all(isinstance(x, Data) for x in data):
                data = [d.data for d in data if hasattr(d, "data")]
            elif not all(isinstance(x, dict) for x in data):
                msg = "List items must be either all Data objects or all dictionaries"
                raise ValueError(msg)
            self._update(data, **kwargs)
        elif isinstance(data, dict | pd.DataFrame):  # Fixed type check syntax
            self._update(data, **kwargs)

    def _update(self, data, **kwargs):
        """Helper method to update Table with new data."""
        preserve_none_cols: pd.Index | None = None
        if "columns" in kwargs and kwargs["columns"] is not None:
            _normalize_explicit_columns(kwargs)
        elif kwargs.get("columns") is None:
            if isinstance(data, dict):
                raw_cols = list(data.keys())
                if any(col is None for col in raw_cols):
                    preserve_none_cols = pd.Index(raw_cols, dtype=object)
            elif isinstance(data, list) and data and any(None in row for row in data if isinstance(row, dict)):
                raw_cols = list(dict.fromkeys(col for row in data if isinstance(row, dict) for col in row))
                preserve_none_cols = pd.Index(raw_cols, dtype=object)
            elif isinstance(data, pd.DataFrame) and any(col is None for col in data.columns):
                preserve_none_cols = pd.Index(list(data.columns), dtype=object)

        new_df = pd.DataFrame(data, **kwargs)
        if preserve_none_cols is not None and len(new_df.columns) == len(preserve_none_cols):
            new_df.columns = preserve_none_cols
        self._update_inplace(new_df)

    def _to_records(self) -> list[dict]:
        """Convert rows to dictionaries while preserving None for missing string cells across pandas 2 and 3."""
        return dataframe_to_records(self)

    # Update property accessors
    @property
    def text_key(self) -> str:
        return self._text_key

    @text_key.setter
    def text_key(self, value: str) -> None:
        if value not in self.columns:
            msg = f"Text key '{value}' not found in Table columns"
            raise ValueError(msg)
        self._text_key = value

    @property
    def default_value(self) -> str:
        return self._default_value

    @default_value.setter
    def default_value(self, value: str) -> None:
        self._default_value = value

    def to_data_list(self) -> list[Data]:
        """Converts the Table back to a list of Data objects."""
        list_of_dicts = self._to_records()
        # suggested change: [Data(**row) for row in list_of_dicts]
        return [Data(data=row) for row in list_of_dicts]

    def add_row(self, data: dict | Data) -> "Table":
        """Adds a single row to the dataset.

        Args:
            data: Either a Data object or a dictionary to add as a new row

        Returns:
            Table: A new Table with the added row

        Example:
            >>> dataset = Table([{"name": "John"}])
            >>> dataset = dataset.add_row({"name": "Jane"})
        """
        if isinstance(data, Data):
            data = data.data
        new_df = self._constructor([data])
        return cast("Table", pd.concat([self, new_df], ignore_index=True))

    def add_rows(self, data: list[dict | Data]) -> "Table":
        """Adds multiple rows to the dataset.

        Args:
            data: List of Data objects or dictionaries to add as new rows

        Returns:
            Table: A new Table with the added rows
        """
        processed_data = []
        for item in data:
            if isinstance(item, Data):
                processed_data.append(item.data)
            else:
                processed_data.append(item)
        new_df = self._constructor(processed_data)
        return cast("Table", pd.concat([self, new_df], ignore_index=True))

    @property
    def _constructor(self):
        def _c(*args, **kwargs):
            return Table(*args, **kwargs).__finalize__(self)

        return _c

    def __bool__(self):
        """Truth value testing for the Table.

        Returns True if the Table has at least one row, False otherwise.
        """
        return not self.empty

    def __repr__(self) -> str:
        # Disable column-width truncation so agent observations include full content.
        # Pandas default (50 chars) silently truncates Memory Base / Knowledge Base results.
        with pd.option_context("display.max_colwidth", None):
            return super().__repr__()

    __str__ = __repr__

    __hash__ = None  # Tables are mutable and shouldn't be hashable

    _CONTENT_COLUMNS = frozenset(
        {
            "text",
            "content",
            "output",
            "summary",
            "result",
            "answer",
            "response",
        }
    )
    _SYSTEM_COLUMNS = frozenset(
        {
            "timestamp",
            "sender",
            "sender_name",
            "session_id",
            "context_id",
            "flow_id",
            "files",
            "error",
            "edit",
        }
    )

    def smart_column_order(self) -> "DataFrame":
        """Reorder columns: content-like columns first, system metadata last."""
        if self.empty:
            return self

        content_idx: list[int] = []
        system_idx: list[int] = []
        regular_idx: list[int] = []
        for idx, col in enumerate(self.columns):
            if isinstance(col, str) and col.lower() in self._CONTENT_COLUMNS:
                content_idx.append(idx)
            elif isinstance(col, str) and (col.lower() in self._SYSTEM_COLUMNS or col.startswith("_")):
                system_idx.append(idx)
            else:
                regular_idx.append(idx)

        return self.iloc[:, content_idx + regular_idx + system_idx]

    def to_lc_documents(self) -> list[Document]:
        """Converts the Table to a list of Documents.

        Returns:
            list[Document]: The converted list of Documents.
        """
        list_of_dicts = self._to_records()
        documents = []
        for row in list_of_dicts:
            data_copy = row.copy()
            text = data_copy.pop(self._text_key, self._default_value)
            if isinstance(text, str):
                documents.append(Document(page_content=text, metadata=data_copy))
            else:
                documents.append(Document(page_content=str(text), metadata=data_copy))
        return documents

    def _docs_to_dataframe(self, docs):
        """Converts a list of Documents to a Table.

        Args:
            docs: List of Document objects

        Returns:
            Table: A new Table with the converted Documents
        """
        return Table(docs)

    def __eq__(self, other):
        """Override equality to handle comparison with empty Tables and non-Table objects."""
        if self.empty:
            return False
        if isinstance(other, list) and not other:  # Empty list case
            return False
        if not isinstance(other, Table | pd.DataFrame):  # Non-Table case
            return False
        return super().__eq__(other)

    def to_data(self) -> Data:
        """Convert this Table to a Data object.

        Returns:
            Data: A Data object containing the Table records under 'results' key.
        """
        dict_list = self._to_records()
        return Data(data={"results": dict_list})

    def to_message(self) -> "Message":
        from lfx.schema.message import Message

        # Process Table similar to the _safe_convert method
        # Remove empty rows
        processed_df = self.dropna(how="all")
        # Remove empty lines in each cell
        processed_df = processed_df.replace(r"^\s*$", "", regex=True)
        # Replace multiple newlines with a single newline
        processed_df = processed_df.replace(r"\n+", "\n", regex=True)
        # Replace pipe characters to avoid markdown table issues
        processed_df = processed_df.replace(r"\|", r"\\|", regex=True)
        processed_df = processed_df.map(lambda x: str(x).replace("\n", "<br/>") if isinstance(x, str) else x)
        # Convert to markdown and wrap in a Message
        processed_df = restore_missing_strings(processed_df)
        return Message(text=processed_df.to_markdown(index=False))


# DataFrame class is maintained for backwards compatibility - it is now an alias to Table
# All new code should use Table instead of DataFrame
DataFrame = Table
