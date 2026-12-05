"""Vectorized normalization of keys, dates, and monetary amounts."""

from __future__ import annotations

from dataclasses import dataclass
import re

import numpy as np
import pandas as pd

CURRENCY_CLEAN_RE = re.compile(r"[\$€£¥₹\s]")
ACCOUNTING_NEG_RE = re.compile(r"^\((.+)\)$")
FLOAT_INT_KEY_RE = re.compile(r"^([+-]?\d+)\.0+$")
TRAILING_MINUS_RE = re.compile(r"^(.+)-$")
CR_DR_RE = re.compile(r"^(?:(CR|DR)\s*(.+?)|(.+?)\s*(CR|DR))$", re.IGNORECASE)


@dataclass
class NormalizedDataset:
    """Container for a normalized dataset and pre-reconciliation data-quality flags."""

    df: pd.DataFrame
    raw_row_count: int
    null_key_mask: pd.Series
    invalid_amount_mask: pd.Series
    null_key_rows: pd.DataFrame
    invalid_amount_rows: pd.DataFrame
    data_quality_rows: pd.DataFrame
    null_key_valid_amount_sum: float
    valid_amount_sum: float
    dataset_label: str

    @property
    def null_key_count(self) -> int:
        """Number of rows with one or more null/blank key columns."""
        return int(self.null_key_mask.sum())

    @property
    def invalid_amount_count(self) -> int:
        """Number of rows with missing or non-numeric amount values."""
        return int(self.invalid_amount_mask.sum())

    @property
    def valid_key_df(self) -> pd.DataFrame:
        """Return only rows whose key columns are all non-null and non-blank."""
        if not bool(self.null_key_mask.any()):
            return self.df
        return self.df.loc[~self.null_key_mask].copy()


def _normalize_string_series(series: pd.Series, case_mode: str) -> pd.Series:
    """Trim whitespace, normalize float-like integer strings, and standardize case."""
    if pd.api.types.is_float_dtype(series):
        non_na = series.dropna()
        if not non_na.empty and bool((non_na % 1 == 0).all()):
            series = series.astype("Int64")

    is_na = series.isna()
    text = series.astype(str).str.strip()
    # Normalize float-like integer keys read from Excel as strings (e.g. "1001.0" -> "1001").
    text = text.str.replace(FLOAT_INT_KEY_RE, r"\1", regex=True)

    if case_mode == "upper":
        text = text.str.upper()
    elif case_mode == "lower":
        text = text.str.lower()

    # Preserve nulls and treat empty/whitespace-only strings as NA.
    empty_mask = is_na | (text == "") | (text.str.lower().isin({"nan", "none", "null"}))
    return text.mask(empty_mask, other=np.nan)


def _normalize_amount_series(
    series: pd.Series,
    decimal_separator: str = ".",
    thousands_separator: str = ",",
) -> tuple[pd.Series, pd.Series]:
    """Vectorized currency/separator stripping, sign parsing, and numeric conversion.

    Handles:
      - Currency symbols ($, €, £, ¥, ₹) and whitespace
      - Configurable thousands & decimal separators
      - Accounting parentheses: (1250.50) -> -1250.50
      - Trailing minus: 1250.50- -> -1250.50
      - CR / DR markers: 1250.50 DR -> -1250.50, 1250.50 CR -> +1250.50
    """
    is_na = series.isna()
    if pd.api.types.is_numeric_dtype(series):
        numeric = series.astype("float64")
        invalid_mask = numeric.isna() | ~np.isfinite(numeric)
        return numeric.mask(invalid_mask, np.nan), invalid_mask

    raw_text = series.astype(str).str.strip()
    blank_mask = is_na | (raw_text == "") | (raw_text.str.lower().isin({"nan", "none", "null"}))

    # Detect CR/DR indicators before stripping spaces/symbols.
    upper_text = raw_text.str.upper()
    is_dr = upper_text.str.contains(r"(?:^DR\b|\bDR$)", regex=True)
    is_cr = upper_text.str.contains(r"(?:^CR\b|\bCR$)", regex=True)
    cleaned = raw_text.str.replace(r"(?i)(?:^\s*(?:CR|DR)\s*|\s*(?:CR|DR)\s*$)", "", regex=True)

    # Strip currency symbols and whitespace.
    cleaned = cleaned.str.replace(CURRENCY_CLEAN_RE, "", regex=True)

    # Remove thousands separator, then normalize decimal separator to '.'.
    if thousands_separator:
        cleaned = cleaned.str.replace(re.escape(thousands_separator), "", regex=True)
    if decimal_separator and decimal_separator != ".":
        cleaned = cleaned.str.replace(decimal_separator, ".", regex=False)

    # Support accounting negatives "(1250.50)" and trailing minus "1250.50-".
    cleaned = cleaned.str.replace(ACCOUNTING_NEG_RE, r"-\1", regex=True)
    cleaned = cleaned.str.replace(TRAILING_MINUS_RE, r"-\1", regex=True)

    numeric = pd.to_numeric(cleaned, errors="coerce").astype("float64")
    # Apply DR negativity (CR remains positive unless already explicitly negated).
    numeric = numeric.where(~(is_dr & ~is_cr & numeric.notna() & (numeric > 0)), -numeric)

    invalid_mask = blank_mask | numeric.isna() | ~np.isfinite(numeric)
    numeric = numeric.mask(invalid_mask, np.nan)
    return numeric, invalid_mask


def _normalize_date_series(series: pd.Series) -> pd.Series:
    """Parse dates vectorized and format valid dates as ISO YYYY-MM-DD strings."""
    if pd.api.types.is_datetime64_any_dtype(series):
        parsed = series
    else:
        text = series.astype(str).str.strip()
        text = text.mask(series.isna() | (text == ""), np.nan)
        parsed = pd.to_datetime(text, errors="coerce", format="mixed")
    formatted = parsed.dt.strftime("%Y-%m-%d")
    return formatted


def _build_data_quality_table(
    raw_df: pd.DataFrame,
    null_key_mask: pd.Series,
    invalid_amount_mask: pd.Series,
    dataset_label: str,
) -> pd.DataFrame:
    """Build combined Data_Quality table listing null-key and invalid-amount rows with row numbers."""
    combined_mask = null_key_mask | invalid_amount_mask
    if not bool(combined_mask.any()):
        cols = ["dataset", "row_number", "issue_type", *[c for c in raw_df.columns if c != "row_number"]]
        return pd.DataFrame(columns=cols)

    dq_rows = raw_df.loc[combined_mask].copy()
    nk = null_key_mask.loc[combined_mask]
    ia = invalid_amount_mask.loc[combined_mask]

    issue_types = np.where(
        nk & ia,
        "NULL_KEY; INVALID_AMOUNT",
        np.where(nk, "NULL_KEY", "INVALID_AMOUNT"),
    )

    other_cols = [c for c in dq_rows.columns if c != "row_number"]
    dq_rows = dq_rows[["row_number", *other_cols]].copy()
    dq_rows.insert(0, "dataset", dataset_label)
    dq_rows.insert(2, "issue_type", issue_types)
    return dq_rows.reset_index(drop=True)


def normalize_dataset(
    df: pd.DataFrame,
    keys: list[str],
    amount_col: str,
    date_col: str | None = None,
    case_mode: str = "upper",
    dataset_label: str = "dataset",
    decimal_separator: str = ".",
    thousands_separator: str = ",",
) -> NormalizedDataset:
    """Normalize key columns, optional date column, and amount column in a vectorized pass.

    Validates column presence, preserves/generates 1-based file ``row_number``, and captures
    null-key and invalid-amount masks/tables before matching.
    """
    missing_cols = [c for c in [*keys, amount_col] if c not in df.columns]
    if date_col and date_col not in df.columns:
        missing_cols.append(date_col)
    if missing_cols:
        raise ValueError(
            f"Cannot normalize {dataset_label}: missing column(s) {sorted(set(missing_cols))}. "
            f"Available: {list(df.columns)}"
        )

    raw_row_count = len(df)
    working_raw = df.copy()
    if "row_number" not in working_raw.columns:
        working_raw["row_number"] = np.arange(2, raw_row_count + 2, dtype=np.int64)

    if raw_row_count == 0:
        empty = working_raw.copy()
        empty[amount_col] = pd.Series(dtype="float64")
        false_mask = pd.Series(dtype=bool)
        dq_empty = _build_data_quality_table(working_raw, false_mask, false_mask, dataset_label)
        return NormalizedDataset(
            df=empty,
            raw_row_count=0,
            null_key_mask=false_mask,
            invalid_amount_mask=false_mask,
            null_key_rows=empty.copy(),
            invalid_amount_rows=empty.copy(),
            data_quality_rows=dq_empty,
            null_key_valid_amount_sum=0.0,
            valid_amount_sum=0.0,
            dataset_label=dataset_label,
        )

    norm_df = working_raw.copy()
    raw_amount_col = norm_df[amount_col]

    # Parse date column first if present so date keys normalize to YYYY-MM-DD consistently.
    if date_col is not None:
        parsed_dates = _normalize_date_series(norm_df[date_col])
        norm_df[date_col] = parsed_dates

    null_key_mask = pd.Series(False, index=norm_df.index, dtype=bool)
    for key_col in keys:
        if date_col is not None and key_col == date_col:
            key_series = norm_df[key_col]
            key_null = key_series.isna() | (key_series.astype(str).str.strip() == "")
            norm_df[key_col] = key_series.mask(key_null, np.nan)
        else:
            norm_series = _normalize_string_series(norm_df[key_col], case_mode=case_mode)
            key_null = norm_series.isna()
            norm_df[key_col] = norm_series
        null_key_mask = null_key_mask | key_null

    numeric_amount, invalid_amount_mask = _normalize_amount_series(
        raw_amount_col,
        decimal_separator=decimal_separator,
        thousands_separator=thousands_separator,
    )
    norm_df[amount_col] = numeric_amount

    null_key_rows = (
        working_raw.loc[null_key_mask].copy()
        if bool(null_key_mask.any())
        else working_raw.iloc[0:0].copy()
    )
    invalid_amount_rows = (
        working_raw.loc[invalid_amount_mask].copy()
        if bool(invalid_amount_mask.any())
        else working_raw.iloc[0:0].copy()
    )
    data_quality_rows = _build_data_quality_table(
        working_raw, null_key_mask, invalid_amount_mask, dataset_label
    )

    valid_amount_sum = float(numeric_amount.sum(skipna=True))
    null_key_valid_amount_sum = (
        float(numeric_amount.loc[null_key_mask].sum(skipna=True))
        if bool(null_key_mask.any())
        else 0.0
    )

    return NormalizedDataset(
        df=norm_df,
        raw_row_count=raw_row_count,
        null_key_mask=null_key_mask,
        invalid_amount_mask=invalid_amount_mask,
        null_key_rows=null_key_rows,
        invalid_amount_rows=invalid_amount_rows,
        data_quality_rows=data_quality_rows,
        null_key_valid_amount_sum=null_key_valid_amount_sum,
        valid_amount_sum=valid_amount_sum,
        dataset_label=dataset_label,
    )
