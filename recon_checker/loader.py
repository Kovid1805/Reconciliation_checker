"""Dataset loading, chunked CSV reading, and SHA-256 file hashing."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

LARGE_CSV_THRESHOLD_BYTES = 20 * 1024 * 1024  # 20 MB


class DataLoadError(RuntimeError):
    """Raised when an input file is missing, unreadable, unsupported, or missing columns."""


def compute_file_sha256(file_path: str | Path, chunk_bytes: int = 1_048_576) -> str:
    """Compute the SHA-256 hex digest of a file using streaming reads."""
    path = Path(file_path)
    if not path.exists() or not path.is_file():
        raise DataLoadError(f"Cannot hash missing file: {path}")

    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(chunk_bytes):
            hasher.update(block)
    return hasher.hexdigest()


def _validate_required_columns(
    df: pd.DataFrame, required_columns: list[str], file_path: Path, dataset_label: str
) -> None:
    """Ensure all required columns are present after applying column mappings."""
    missing = [col for col in required_columns if col not in df.columns]
    if missing:
        available = list(df.columns)
        raise DataLoadError(
            f"{dataset_label} file '{file_path}' is missing required column(s): "
            f"{missing}. Available columns (after mapping): {available}"
        )


def _resolve_raw_usecols(
    header_cols: list[str],
    rename_map: dict[str, str],
    required_columns: list[str] | None,
) -> list[str] | None:
    """Determine which raw CSV columns to read when column pruning is safe."""
    if not required_columns:
        return None
    reverse_map: dict[str, list[str]] = {}
    for raw_col, mapped_col in rename_map.items():
        reverse_map.setdefault(mapped_col, []).append(raw_col)

    needed_raw: set[str] = set()
    header_set = set(header_cols)
    for req in required_columns:
        if req in header_set and req not in rename_map:
            needed_raw.add(req)
        for candidate in reverse_map.get(req, []):
            if candidate in header_set:
                needed_raw.add(candidate)
    # Keep all columns unless file is wide; returning None preserves extra metadata columns.
    return None


def _read_csv_efficient(
    path: Path,
    chunk_size: int,
    rename_map: dict[str, str],
    required_columns: list[str] | None,
) -> pd.DataFrame:
    """Read a CSV file using string dtypes and chunked reading for large files."""
    file_size = path.stat().st_size
    try:
        # Read header first to validate columns early without loading millions of rows.
        header_df = pd.read_csv(path, nrows=0, dtype=str)
    except pd.errors.EmptyDataError:
        return pd.DataFrame(columns=required_columns or [])
    except Exception as exc:
        raise DataLoadError(f"Failed to read CSV header from '{path}': {exc}") from exc

    header_cols = [str(c).strip() for c in header_df.columns]
    if rename_map:
        mapped_cols = [rename_map.get(c, c) for c in header_cols]
    else:
        mapped_cols = header_cols

    if required_columns:
        missing = [c for c in required_columns if c not in mapped_cols]
        if missing:
            raise DataLoadError(
                f"Input file '{path}' is missing required column(s): {missing}. "
                f"Available columns (after mapping): {mapped_cols}"
            )

    usecols = _resolve_raw_usecols(header_cols, rename_map, required_columns)
    use_chunks = file_size >= LARGE_CSV_THRESHOLD_BYTES and chunk_size > 0

    try:
        if use_chunks:
            logger.info(
                "Reading large CSV '%s' (%.2f MB) in chunks of %d rows",
                path.name,
                file_size / (1024 * 1024),
                chunk_size,
            )
            chunks: list[pd.DataFrame] = []
            reader = pd.read_csv(
                path,
                dtype=str,
                keep_default_na=False,
                na_filter=False,
                chunksize=chunk_size,
                usecols=usecols,
                low_memory=False,
            )
            for idx, chunk in enumerate(reader, start=1):
                chunk.columns = [str(c).strip() for c in chunk.columns]
                if rename_map:
                    chunk = chunk.rename(columns=rename_map)
                chunks.append(chunk)
                logger.debug("Loaded chunk %d (%d rows) from %s", idx, len(chunk), path.name)
            if not chunks:
                return pd.DataFrame(columns=mapped_cols)
            df = pd.concat(chunks, ignore_index=True)
        else:
            df = pd.read_csv(
                path,
                dtype=str,
                keep_default_na=False,
                na_filter=False,
                usecols=usecols,
                low_memory=False,
            )
            df.columns = [str(c).strip() for c in df.columns]
            if rename_map:
                df = df.rename(columns=rename_map)
    except DataLoadError:
        raise
    except Exception as exc:
        raise DataLoadError(f"Failed to read CSV file '{path}': {exc}") from exc

    return df


def _read_excel_efficient(
    path: Path,
    rename_map: dict[str, str],
) -> pd.DataFrame:
    """Read an Excel (.xlsx) workbook into a string-typed DataFrame."""
    try:
        df = pd.read_excel(
            path,
            engine="openpyxl",
            dtype=str,
            keep_default_na=False,
            na_filter=False,
        )
    except Exception as exc:
        raise DataLoadError(f"Failed to read Excel file '{path}': {exc}") from exc

    df.columns = [str(c).strip() for c in df.columns]
    if rename_map:
        df = df.rename(columns=rename_map)
    return df


def load_dataset(
    file_path: str | Path,
    rename_map: dict[str, str] | None = None,
    required_columns: list[str] | None = None,
    chunk_size: int = 250_000,
    dataset_label: str = "Dataset",
) -> pd.DataFrame:
    """Load a CSV or Excel (.xlsx) file, apply column mappings, and validate columns."""
    path = Path(file_path)
    if not path.exists():
        raise DataLoadError(f"{dataset_label} file not found: {path}")
    if not path.is_file():
        raise DataLoadError(f"{dataset_label} path is not a file: {path}")

    suffix = path.suffix.lower()
    effective_rename = rename_map or {}

    if suffix == ".csv":
        df = _read_csv_efficient(path, chunk_size, effective_rename, required_columns)
    elif suffix in {".xlsx", ".xlsm"}:
        df = _read_excel_efficient(path, effective_rename)
    else:
        raise DataLoadError(
            f"Unsupported file format '{suffix}' for {dataset_label} '{path}'. "
            "Supported formats: .csv, .xlsx"
        )

    if required_columns:
        _validate_required_columns(df, required_columns, path, dataset_label)

    # Preserve 1-based physical file row number (header = row 1, first data row = row 2).
    if not df.empty:
        df["row_number"] = np.arange(2, len(df) + 2, dtype=np.int64)
    else:
        df["row_number"] = pd.Series(dtype="int64")

    logger.info("Loaded %s '%s': %d rows, %d columns", dataset_label, path.name, len(df), len(df.columns))
    return df
