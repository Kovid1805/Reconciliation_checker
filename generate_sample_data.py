"""Generate realistic sample datasets (10k default or 1M benchmark) and manifest JSON."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import time
from typing import Any

import numpy as np
import pandas as pd


def generate_datasets(
    output_dir: str | Path,
    num_rows: int = 10_000,
    seed: int = 42,
    inject_issues: bool = True,
) -> tuple[Path, Path, Path | None]:
    """Generate paired ledger (source) and bank statement (target) CSV datasets.

    When ``inject_issues=True`` and ``num_rows >= 800``, injects disjoint exceptions and writes
    ``injected_issues.json`` containing the exact keys and row numbers of every injected issue.
    """
    rng = np.random.default_rng(seed)
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    ids = np.char.add("TXN-", np.char.zfill(np.arange(1, num_rows + 1).astype(str), 7))
    start_date = np.datetime64("2026-01-01")
    day_offsets = rng.integers(0, 90, size=num_rows)
    dates = (start_date + day_offsets.astype("timedelta64[D]")).astype(str)
    amounts = np.round(rng.uniform(10.0, 25000.0, size=num_rows), 2)
    channels = rng.choice(["ACH", "WIRE", "CARD", "CHECK"], size=num_rows)

    ledger_df = pd.DataFrame(
        {
            "txn_id": ids,
            "txn_date": dates,
            "ledger_amount": amounts,
            "channel": channels,
        }
    )

    bank_df = pd.DataFrame(
        {
            "bank_ref": ids.copy(),
            "posting_date": dates.copy(),
            "statement_amount": amounts.copy(),
            "bank_code": rng.choice(["BK01", "BK02", "BK03"], size=num_rows),
        }
    )

    manifest: dict[str, Any] | None = None

    if inject_issues and num_rows >= 800:
        # Use disjoint slices based on base row index before any drops/concats.
        drop_target_idx = np.arange(10, 60)       # 50 missing in target
        drop_source_idx = np.arange(100, 150)     # 50 missing in source
        within_tol_idx = np.arange(200, 215)      # 15 within tolerance (0.005 <= 0.01)
        outside_tol_idx = np.arange(220, 245)     # 25 true mismatches (> 0.01)
        fmt_idx = np.arange(300, 350)             # 50 key formatting variations
        src_dup_idx = np.arange(400, 415)         # 15 duplicated source keys (30 rows)
        tgt_dup_idx = np.arange(420, 435)         # 15 duplicated target keys (30 rows)
        curr_idx = np.arange(500, 525)            # 25 currency-formatted amounts
        src_bad_amt_idx = np.arange(700, 703)     # 3 malformed amounts in source
        tgt_bad_amt_idx = np.arange(705, 708)     # 3 malformed amounts in target

        def _keys_from(df: pd.DataFrame, id_col: str, dt_col: str, indices: np.ndarray) -> list[dict[str, str]]:
            sub = df.loc[indices, [id_col, dt_col]]
            return [
                {"transaction_id": str(r[id_col]).strip().upper(), "date": str(r[dt_col]).strip()}
                for _, r in sub.iterrows()
            ]

        missing_in_target_keys = _keys_from(ledger_df, "txn_id", "txn_date", drop_target_idx)
        missing_in_source_keys = _keys_from(bank_df, "bank_ref", "posting_date", drop_source_idx)
        within_tol_keys = _keys_from(ledger_df, "txn_id", "txn_date", within_tol_idx)
        true_mismatch_keys = _keys_from(ledger_df, "txn_id", "txn_date", outside_tol_idx)
        src_dup_keys = _keys_from(ledger_df, "txn_id", "txn_date", src_dup_idx)
        tgt_dup_keys = _keys_from(bank_df, "bank_ref", "posting_date", tgt_dup_idx)
        src_bad_amt_keys = _keys_from(ledger_df, "txn_id", "txn_date", src_bad_amt_idx)
        tgt_bad_amt_keys = _keys_from(bank_df, "bank_ref", "posting_date", tgt_bad_amt_idx)

        # Apply tolerance/mismatch edits
        bank_df.loc[within_tol_idx, "statement_amount"] = np.round(
            bank_df.loc[within_tol_idx, "statement_amount"] + 0.005, 3
        )
        bank_df.loc[outside_tol_idx, "statement_amount"] = np.round(
            bank_df.loc[outside_tol_idx, "statement_amount"]
            + rng.uniform(1.25, 250.0, size=len(outside_tol_idx)),
            2,
        )

        # Apply key formatting variations
        bank_df.loc[fmt_idx, "bank_ref"] = "  " + bank_df.loc[fmt_idx, "bank_ref"].str.lower() + " "

        # Prepare exact-clone duplicate copies before dropping
        src_dup_rows = ledger_df.loc[src_dup_idx].copy()
        tgt_dup_rows = bank_df.loc[tgt_dup_idx].copy()

        # Format numeric amounts cleanly as strings before injecting text errors
        ledger_df["ledger_amount"] = ledger_df["ledger_amount"].map(lambda v: f"{v:.2f}")
        bank_df["statement_amount"] = bank_df["statement_amount"].map(lambda v: f"{v:.2f}")
        src_dup_rows["ledger_amount"] = src_dup_rows["ledger_amount"].map(lambda v: f"{v:.2f}")
        tgt_dup_rows["statement_amount"] = tgt_dup_rows["statement_amount"].map(lambda v: f"{v:.2f}")

        # Currency formatting on valid rows
        ledger_df.loc[curr_idx, "ledger_amount"] = "$" + ledger_df.loc[curr_idx, "ledger_amount"]

        # Malformed amounts on disjoint valid-key rows
        bad_src_vals = ["N/A", "INVALID", "ERR_AMT"]
        bad_tgt_vals = ["PENDING", "--", "bad_num"]
        ledger_df.loc[src_bad_amt_idx, "ledger_amount"] = bad_src_vals
        bank_df.loc[tgt_bad_amt_idx, "statement_amount"] = bad_tgt_vals

        # Drop missing rows, then reset index cleanly
        bank_df = bank_df.drop(index=drop_target_idx).reset_index(drop=True)
        ledger_df = ledger_df.drop(index=drop_source_idx).reset_index(drop=True)

        # Append duplicate clones
        ledger_df = pd.concat([ledger_df, src_dup_rows], ignore_index=True)
        bank_df = pd.concat([bank_df, tgt_dup_rows], ignore_index=True)

        # Append dedicated null/blank key rows so they don't orphan unrelated matched keys
        null_src_df = pd.DataFrame(
            {
                "txn_id": ["", "   ", None],
                "txn_date": ["2026-01-15", "2026-01-16", "2026-01-17"],
                "ledger_amount": ["100.00", "200.00", "300.00"],
                "channel": ["ACH", "WIRE", "CARD"],
            }
        )
        null_tgt_df = pd.DataFrame(
            {
                "bank_ref": ["", None],
                "posting_date": ["2026-01-18", "2026-01-19"],
                "statement_amount": ["150.00", "250.00"],
                "bank_code": ["BK01", "BK02"],
            }
        )
        src_null_start_row = len(ledger_df) + 2
        tgt_null_start_row = len(bank_df) + 2
        ledger_df = pd.concat([ledger_df, null_src_df], ignore_index=True)
        bank_df = pd.concat([bank_df, null_tgt_df], ignore_index=True)

        manifest = {
            "num_base_rows": num_rows,
            "seed": seed,
            "missing_in_target": missing_in_target_keys,
            "missing_in_source": missing_in_source_keys,
            "within_tolerance": within_tol_keys,
            "true_mismatches": true_mismatch_keys,
            "duplicates": {
                "source_keys": src_dup_keys,
                "target_keys": tgt_dup_keys,
                "expected_duplicate_rows": (len(src_dup_keys) + len(tgt_dup_keys)) * 2,
            },
            "duplicate_affected_mismatches": src_dup_keys + tgt_dup_keys,
            "null_keys": {
                "source_row_numbers": [src_null_start_row, src_null_start_row + 1, src_null_start_row + 2],
                "target_row_numbers": [tgt_null_start_row, tgt_null_start_row + 1],
                "total_count": 5,
            },
            "invalid_amounts": {
                "source": [
                    {**k, "raw_value": v} for k, v in zip(src_bad_amt_keys, bad_src_vals)
                ],
                "target": [
                    {**k, "raw_value": v} for k, v in zip(tgt_bad_amt_keys, bad_tgt_vals)
                ],
                "total_count": 6,
            },
            "notes": (
                "Exact-clone duplicates sum to 2x on one side and 1x on the other, so they appear "
                "both in Duplicates and as DUPLICATE_AFFECTED in Amount_Mismatches (excluded from C7). "
                "Malformed amounts appear in Data_Quality and get AMOUNT_UNPARSEABLE in Matched."
            ),
        }

    suffix = "1m" if num_rows >= 1_000_000 else ("sample" if inject_issues else "clean")
    source_path = out_path / f"ledger_{suffix}.csv"
    target_path = out_path / f"bank_{suffix}.csv"
    manifest_path: Path | None = None

    if not inject_issues:
        # Match formatting variations cleanly while keeping all 8 controls PASSing
        ledger_df["ledger_amount"] = ledger_df["ledger_amount"].map(lambda v: f"{v:.2f}")
        bank_df["statement_amount"] = bank_df["statement_amount"].map(lambda v: f"{v:.2f}")

    ledger_df.to_csv(source_path, index=False)
    bank_df.to_csv(target_path, index=False)

    if manifest is not None and num_rows < 1_000_000:
        manifest_path = out_path / "injected_issues.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    return source_path, target_path, manifest_path


def main() -> None:
    """CLI entry point for sample and benchmark dataset generation."""
    parser = argparse.ArgumentParser(description="Generate sample or benchmark datasets.")
    parser.add_argument(
        "--output-dir",
        default="data/sample",
        help="Target directory for generated CSVs (default: data/sample).",
    )
    parser.add_argument(
        "--rows",
        type=int,
        default=10_000,
        help="Number of base rows to generate (default: 10000).",
    )
    parser.add_argument(
        "--benchmark",
        action="store_true",
        help="Generate 1,000,000-row benchmark datasets with injected exceptions.",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Also generate clean matching sample datasets (ledger_clean.csv / bank_clean.csv).",
    )
    args = parser.parse_args()

    rows = 1_000_000 if args.benchmark else args.rows
    t0 = time.perf_counter()
    src, tgt, manifest = generate_datasets(args.output_dir, num_rows=rows, inject_issues=True)
    elapsed = time.perf_counter() - t0
    print(f"Generated {rows:,} base rows in {elapsed:.2f}s:")
    print(f"  Source  : {src}")
    print(f"  Target  : {tgt}")
    if manifest:
        print(f"  Manifest: {manifest}")
    if args.clean and not args.benchmark:
        c_src, c_tgt, _ = generate_datasets(args.output_dir, num_rows=rows, inject_issues=False)
        print(f"  Clean Source: {c_src}")
        print(f"  Clean Target: {c_tgt}")


if __name__ == "__main__":
    main()
