"""Vectorized reconciliation engine: duplicate detection, outer merge, and variance bridge."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .config import ReconConfig
from .normalizer import NormalizedDataset


@dataclass
class DatasetSummary:
    """Summary metrics for one side of the reconciliation."""

    raw_row_count: int
    valid_key_row_count: int
    unique_key_count: int
    null_key_count: int
    invalid_amount_count: int
    duplicate_row_count: int
    duplicate_key_count: int
    duplicate_excess_rows: int
    total_amount: float


@dataclass
class VarianceBridge:
    """Exact decomposition of (Source Total Amount - Target Total Amount)."""

    control_total_diff: float
    missing_in_target_amount: float
    missing_in_source_amount: float
    net_true_mismatch_diff: float
    duplicate_effect: float
    within_tolerance_diff: float
    invalid_and_null_row_effect: float
    explained_total: float
    unexplained_residual: float


@dataclass
class ReconciliationResult:
    """Complete reconciliation output dataframes and summary statistics."""

    matched: pd.DataFrame
    missing_in_target: pd.DataFrame
    missing_in_source: pd.DataFrame
    duplicates: pd.DataFrame
    amount_mismatches: pd.DataFrame
    data_quality: pd.DataFrame
    source_summary: DatasetSummary
    target_summary: DatasetSummary
    variance_bridge: VarianceBridge
    tolerance: float
    true_mismatch_count: int
    duplicate_affected_mismatch_count: int
    unparseable_amount_match_count: int


def detect_duplicates(
    df: pd.DataFrame,
    keys: list[str],
    amount_col: str,
    dataset_label: str,
) -> tuple[pd.DataFrame, pd.DataFrame, int, int]:
    """Detect duplicate keys in a dataset and return a deduplicated DataFrame for safe merging.

    Returns:
      - duplicates_report: all copies of duplicated keys with ``dataset``, ``row_number``,
        and ``occurrence_count``
      - deduped_df: unique-by-key DataFrame (duplicated keys aggregated via sum of amount)
      - duplicate_row_count: total rows participating in duplicate keys
      - duplicate_key_count: number of distinct keys that have >1 occurrence
    """
    if df.empty:
        empty_dup = df.copy()
        empty_dup.insert(0, "dataset", pd.Series(dtype=str))
        empty_dup["occurrence_count"] = pd.Series(dtype="int64")
        deduped = df.copy()
        deduped["_dup_count"] = pd.Series(dtype="int64")
        deduped["_has_invalid_amt"] = pd.Series(dtype=bool)
        return empty_dup, deduped, 0, 0

    dup_mask = df.duplicated(subset=keys, keep=False)
    if not bool(dup_mask.any()):
        empty_dup = df.iloc[0:0].copy()
        empty_dup.insert(0, "dataset", pd.Series(dtype=str))
        empty_dup["occurrence_count"] = pd.Series(dtype="int64")
        deduped = df.copy()
        deduped["_dup_count"] = np.int64(1)
        deduped["_has_invalid_amt"] = deduped[amount_col].isna()
        return empty_dup, deduped, 0, 0

    dup_rows = df.loc[dup_mask].copy()
    counts = dup_rows.groupby(keys, sort=False)[amount_col].transform("size").astype("int64")

    duplicates_report = dup_rows.copy()
    duplicates_report.insert(0, "dataset", dataset_label)
    duplicates_report["occurrence_count"] = counts
    if "row_number" in duplicates_report.columns:
        ordered_cols = [
            "dataset",
            "row_number",
            *[c for c in duplicates_report.columns if c not in {"dataset", "row_number"}],
        ]
        duplicates_report = duplicates_report[ordered_cols]
    duplicates_report = duplicates_report.sort_values(by=keys, kind="mergesort").reset_index(drop=True)

    duplicate_row_count = int(len(dup_rows))
    duplicate_key_count = int(dup_rows.drop_duplicates(subset=keys).shape[0])

    # Aggregate only duplicated keys to prevent many-to-many merge explosion while keeping
    # the fast unique-row path untouched.
    unique_rows = df.loc[~dup_mask].copy()
    unique_rows["_dup_count"] = np.int64(1)
    unique_rows["_has_invalid_amt"] = unique_rows[amount_col].isna()

    dup_rows_with_flag = dup_rows.copy()
    dup_rows_with_flag["_has_invalid_amt"] = dup_rows_with_flag[amount_col].isna()

    agg_spec: dict[str, str] = {}
    for col in dup_rows_with_flag.columns:
        if col in keys:
            continue
        if col == amount_col:
            agg_spec[col] = "sum"
        elif col == "_has_invalid_amt":
            agg_spec[col] = "any"
        else:
            agg_spec[col] = "first"

    grouped = dup_rows_with_flag.groupby(keys, as_index=False, sort=False)
    if agg_spec:
        agg_dup = grouped.agg(agg_spec)
    else:
        agg_dup = dup_rows_with_flag.drop_duplicates(subset=keys).copy()

    # Preserve NaN when every duplicate copy for a key had an unparseable amount.
    all_invalid_mask = (
        dup_rows_with_flag[amount_col].notna().groupby(
            [dup_rows_with_flag[k] for k in keys], sort=False
        ).any().to_numpy()
    )
    agg_dup[amount_col] = agg_dup[amount_col].where(all_invalid_mask, np.nan)

    dup_counts_per_key = grouped.size()["size"].astype("int64")
    agg_dup["_dup_count"] = dup_counts_per_key.to_numpy()

    deduped_df = pd.concat([unique_rows, agg_dup], ignore_index=True)
    return duplicates_report, deduped_df, duplicate_row_count, duplicate_key_count


def _prefix_non_key_columns(
    df: pd.DataFrame, keys: list[str], side: str
) -> pd.DataFrame:
    """Rename non-key columns with a side suffix so outer merge preserves both sides cleanly."""
    rename_map = {col: f"{col}_{side}" for col in df.columns if col not in keys}
    return df.rename(columns=rename_map)


def _clean_side_metadata(df: pd.DataFrame) -> pd.DataFrame:
    """Rename internal row/dup metadata columns to clean user-facing names."""
    rename_map = {
        "row_number_source": "source_row_number",
        "row_number_target": "target_row_number",
        "_dup_count_source": "source_dup_count",
        "_dup_count_target": "target_dup_count",
    }
    drop_cols = [c for c in ("_has_invalid_amt_source", "_has_invalid_amt_target") if c in df.columns]
    cleaned = df.drop(columns=drop_cols) if drop_cols else df.copy()
    applicable = {k: v for k, v in rename_map.items() if k in cleaned.columns}
    if applicable:
        cleaned = cleaned.rename(columns=applicable)
    return cleaned


def reconcile(
    source: NormalizedDataset,
    target: NormalizedDataset,
    config: ReconConfig,
) -> ReconciliationResult:
    """Run vectorized duplicate detection, outer merge, mismatch classification, and variance bridge."""
    keys = config.keys
    src_amt_col = config.canonical_amount_source
    tgt_amt_col = config.canonical_amount_target
    tolerance = float(config.tolerance)

    src_valid = source.valid_key_df
    tgt_valid = target.valid_key_df

    src_dups, src_dedup, src_dup_rows, src_dup_keys = detect_duplicates(
        src_valid, keys=keys, amount_col=src_amt_col, dataset_label="SOURCE"
    )
    tgt_dups, tgt_dedup, tgt_dup_rows, tgt_dup_keys = detect_duplicates(
        tgt_valid, keys=keys, amount_col=tgt_amt_col, dataset_label="TARGET"
    )

    src_merge_amt = f"{src_amt_col}_source"
    tgt_merge_amt = f"{tgt_amt_col}_target"

    src_prepped = _prefix_non_key_columns(src_dedup, keys=keys, side="source")
    tgt_prepped = _prefix_non_key_columns(tgt_dedup, keys=keys, side="target")

    merged = pd.merge(
        src_prepped,
        tgt_prepped,
        on=keys,
        how="outer",
        indicator=True,
    )

    left_mask = merged["_merge"] == "left_only"
    right_mask = merged["_merge"] == "right_only"
    both_mask = merged["_merge"] == "both"

    # Extract MISSING_IN_TARGET
    src_cols = [*keys, *[c for c in src_prepped.columns if c not in keys]]
    missing_in_target_raw = merged.loc[left_mask, src_cols].reset_index(drop=True)
    missing_in_target_amt = (
        float(missing_in_target_raw[src_merge_amt].sum(skipna=True))
        if not missing_in_target_raw.empty
        else 0.0
    )
    missing_in_target = _clean_side_metadata(missing_in_target_raw)
    missing_in_target["status"] = "MISSING_IN_TARGET"

    # Extract MISSING_IN_SOURCE
    tgt_cols = [*keys, *[c for c in tgt_prepped.columns if c not in keys]]
    missing_in_source_raw = merged.loc[right_mask, tgt_cols].reset_index(drop=True)
    missing_in_source_amt = (
        float(missing_in_source_raw[tgt_merge_amt].sum(skipna=True))
        if not missing_in_source_raw.empty
        else 0.0
    )
    missing_in_source = _clean_side_metadata(missing_in_source_raw)
    missing_in_source["status"] = "MISSING_IN_SOURCE"

    # Process MATCHED records
    matched_raw = merged.loc[both_mask].drop(columns=["_merge"]).reset_index(drop=True)
    if matched_raw.empty:
        matched = _clean_side_metadata(matched_raw)
        matched["amount_diff"] = pd.Series(dtype="float64")
        matched["abs_amount_diff"] = pd.Series(dtype="float64")
        matched["match_status"] = pd.Series(dtype=str)
        matched["root_cause"] = pd.Series(dtype=str)
        amount_mismatches = matched.copy()
        true_mismatch_count = 0
        dup_affected_mismatch_count = 0
        unparseable_match_count = 0
        net_true_mismatch_diff = 0.0
        duplicate_effect = 0.0
        within_tolerance_diff = 0.0
        unparseable_matched_effect = 0.0
    else:
        src_vals = matched_raw[src_merge_amt].astype("float64")
        tgt_vals = matched_raw[tgt_merge_amt].astype("float64")
        src_has_invalid = matched_raw["_has_invalid_amt_source"].fillna(False).to_numpy(dtype=bool)
        tgt_has_invalid = matched_raw["_has_invalid_amt_target"].fillna(False).to_numpy(dtype=bool)

        invalid_pair = src_vals.isna().to_numpy() | tgt_vals.isna().to_numpy() | src_has_invalid | tgt_has_invalid
        diff = src_vals - tgt_vals
        abs_diff = diff.abs()

        # Round to 10 decimal places before boundary check to avoid IEEE-754 artifacts
        # such as 100.01 - 100.00 = 0.010000000000005116 > 0.01.
        outside_tol = (~invalid_pair) & (
            np.round(abs_diff.fillna(0.0), 10) > np.round(tolerance, 10)
        )

        matched = _clean_side_metadata(matched_raw)
        matched["source_dup_count"] = matched["source_dup_count"].astype("int64")
        matched["target_dup_count"] = matched["target_dup_count"].astype("int64")
        dup_affected = (matched["source_dup_count"] > 1) | (matched["target_dup_count"] > 1)

        matched["amount_diff"] = diff
        matched["abs_amount_diff"] = abs_diff
        matched["match_status"] = np.select(
            [invalid_pair, outside_tol],
            ["AMOUNT_UNPARSEABLE", "AMOUNT_MISMATCH"],
            default="MATCHED",
        )
        matched["root_cause"] = np.select(
            [
                invalid_pair,
                outside_tol & dup_affected.to_numpy(),
                outside_tol & ~dup_affected.to_numpy(),
            ],
            ["UNPARSEABLE_AMOUNT", "DUPLICATE_AFFECTED", "TRUE_MISMATCH"],
            default="WITHIN_TOLERANCE",
        )

        amount_mismatches = matched.loc[outside_tol].reset_index(drop=True)
        true_mismatch_count = int((amount_mismatches["root_cause"] == "TRUE_MISMATCH").sum())
        dup_affected_mismatch_count = int((amount_mismatches["root_cause"] == "DUPLICATE_AFFECTED").sum())
        unparseable_match_count = int(invalid_pair.sum())

        # Variance bridge components for matched keys (partitioning 100% of matched keys)
        signed_nan_diff = src_vals.fillna(0.0) - tgt_vals.fillna(0.0)
        unparseable_matched_effect = float(signed_nan_diff.loc[invalid_pair].sum())
        net_true_mismatch_diff = float(
            signed_nan_diff.loc[outside_tol & ~dup_affected.to_numpy()].sum()
        )
        duplicate_effect = float(
            signed_nan_diff.loc[(~invalid_pair) & dup_affected.to_numpy()].sum()
        )
        within_tolerance_diff = float(
            signed_nan_diff.loc[(~invalid_pair) & (~outside_tol) & (~dup_affected.to_numpy())].sum()
        )

    # Combine duplicate reports across both datasets
    if not src_dups.empty and not tgt_dups.empty:
        duplicates = pd.concat([src_dups, tgt_dups], ignore_index=True)
    elif not src_dups.empty:
        duplicates = src_dups
    elif not tgt_dups.empty:
        duplicates = tgt_dups
    else:
        duplicates = pd.DataFrame(columns=["dataset", "row_number", *keys, "occurrence_count"])

    # Combine Data_Quality across both datasets
    if not source.data_quality_rows.empty and not target.data_quality_rows.empty:
        data_quality = pd.concat(
            [source.data_quality_rows, target.data_quality_rows], ignore_index=True
        )
    elif not source.data_quality_rows.empty:
        data_quality = source.data_quality_rows
    elif not target.data_quality_rows.empty:
        data_quality = target.data_quality_rows
    else:
        data_quality = pd.DataFrame(columns=["dataset", "row_number", "issue_type", *keys])

    null_key_net_amount = source.null_key_valid_amount_sum - target.null_key_valid_amount_sum
    invalid_and_null_row_effect = unparseable_matched_effect + null_key_net_amount
    control_total_diff = source.valid_amount_sum - target.valid_amount_sum
    explained_total = (
        missing_in_target_amt
        - missing_in_source_amt
        + net_true_mismatch_diff
        + duplicate_effect
        + within_tolerance_diff
        + invalid_and_null_row_effect
    )
    unexplained_residual = control_total_diff - explained_total
    if abs(unexplained_residual) < 1e-6:
        unexplained_residual = 0.0

    variance_bridge = VarianceBridge(
        control_total_diff=control_total_diff,
        missing_in_target_amount=missing_in_target_amt,
        missing_in_source_amount=missing_in_source_amt,
        net_true_mismatch_diff=net_true_mismatch_diff,
        duplicate_effect=duplicate_effect,
        within_tolerance_diff=within_tolerance_diff,
        invalid_and_null_row_effect=invalid_and_null_row_effect,
        explained_total=explained_total,
        unexplained_residual=unexplained_residual,
    )

    source_summary = DatasetSummary(
        raw_row_count=source.raw_row_count,
        valid_key_row_count=len(src_valid),
        unique_key_count=len(src_dedup),
        null_key_count=source.null_key_count,
        invalid_amount_count=source.invalid_amount_count,
        duplicate_row_count=src_dup_rows,
        duplicate_key_count=src_dup_keys,
        duplicate_excess_rows=src_dup_rows - src_dup_keys,
        total_amount=source.valid_amount_sum,
    )
    target_summary = DatasetSummary(
        raw_row_count=target.raw_row_count,
        valid_key_row_count=len(tgt_valid),
        unique_key_count=len(tgt_dedup),
        null_key_count=target.null_key_count,
        invalid_amount_count=target.invalid_amount_count,
        duplicate_row_count=tgt_dup_rows,
        duplicate_key_count=tgt_dup_keys,
        duplicate_excess_rows=tgt_dup_rows - tgt_dup_keys,
        total_amount=target.valid_amount_sum,
    )

    return ReconciliationResult(
        matched=matched,
        missing_in_target=missing_in_target,
        missing_in_source=missing_in_source,
        duplicates=duplicates,
        amount_mismatches=amount_mismatches,
        data_quality=data_quality,
        source_summary=source_summary,
        target_summary=target_summary,
        variance_bridge=variance_bridge,
        tolerance=tolerance,
        true_mismatch_count=true_mismatch_count,
        duplicate_affected_mismatch_count=dup_affected_mismatch_count,
        unparseable_amount_match_count=unparseable_match_count,
    )
