"""Unit tests for recon_checker.normalizer."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from recon_checker.normalizer import normalize_dataset


def test_normalize_trims_and_standardizes_case() -> None:
    df = pd.DataFrame(
        {
            "transaction_id": ["  txn-001 ", "TxN-002", "txn-003  "],
            "amount": ["100.00", "200.50", "300"],
        }
    )
    norm = normalize_dataset(df, keys=["transaction_id"], amount_col="amount", case_mode="upper")
    assert norm.df["transaction_id"].tolist() == ["TXN-001", "TXN-002", "TXN-003"]
    assert norm.null_key_count == 0
    assert norm.invalid_amount_count == 0


def test_normalize_parses_currency_commas_and_accounting_negatives() -> None:
    df = pd.DataFrame(
        {
            "transaction_id": ["A1", "A2", "A3", "A4"],
            "amount": ["$1,234.56", " € 500.25 ", "(42.10)", "£2,000"],
        }
    )
    norm = normalize_dataset(df, keys=["transaction_id"], amount_col="amount")
    assert norm.invalid_amount_count == 0
    assert norm.df["amount"].tolist() == pytest.approx([1234.56, 500.25, -42.10, 2000.0])
    assert norm.valid_amount_sum == pytest.approx(3692.71)


def test_normalize_trailing_minus_cr_dr_and_european_separators() -> None:
    df = pd.DataFrame(
        {
            "transaction_id": ["A1", "A2", "A3", "A4"],
            "amount": ["125.50-", "500.00 DR", "250.25 CR", "DR 75.00"],
        }
    )
    norm = normalize_dataset(df, keys=["transaction_id"], amount_col="amount")
    assert norm.invalid_amount_count == 0
    assert norm.df["amount"].tolist() == pytest.approx([-125.50, -500.00, 250.25, -75.00])

    eu_df = pd.DataFrame(
        {
            "transaction_id": ["E1", "E2"],
            "amount": ["€ 1.234,56", "2.500,00-"],
        }
    )
    eu_norm = normalize_dataset(
        eu_df,
        keys=["transaction_id"],
        amount_col="amount",
        decimal_separator=",",
        thousands_separator=".",
    )
    assert eu_norm.invalid_amount_count == 0
    assert eu_norm.df["amount"].tolist() == pytest.approx([1234.56, -2500.00])


def test_normalize_flags_null_keys_invalid_amounts_and_data_quality_table() -> None:
    df = pd.DataFrame(
        {
            "transaction_id": ["T1", "", "   ", None, "T5"],
            "amount": ["10.00", "20.00", "N/A", "bad", ""],
        }
    )
    norm = normalize_dataset(df, keys=["transaction_id"], amount_col="amount", dataset_label="SOURCE")
    assert norm.null_key_count == 3
    assert norm.invalid_amount_count == 3
    assert len(norm.valid_key_df) == 2
    assert norm.valid_amount_sum == pytest.approx(30.0)
    assert norm.null_key_valid_amount_sum == pytest.approx(20.0)

    dq = norm.data_quality_rows
    assert len(dq) == 4
    assert dq["row_number"].tolist() == [3, 4, 5, 6]
    assert dq["issue_type"].tolist() == [
        "NULL_KEY",
        "NULL_KEY; INVALID_AMOUNT",
        "NULL_KEY; INVALID_AMOUNT",
        "INVALID_AMOUNT",
    ]


def test_normalize_parses_dates_consistently_for_composite_keys() -> None:
    df = pd.DataFrame(
        {
            "transaction_id": ["t1", "t2"],
            "date": ["01/05/2026", "2026-02-14"],
            "amount": ["100", "200"],
        }
    )
    norm = normalize_dataset(
        df,
        keys=["transaction_id", "date"],
        amount_col="amount",
        date_col="date",
    )
    assert norm.df["date"].tolist() == ["2026-01-05", "2026-02-14"]
    assert norm.df["transaction_id"].tolist() == ["T1", "T2"]


def test_normalize_handles_float_promoted_and_excel_string_keys() -> None:
    df_float = pd.DataFrame(
        {
            "transaction_id": [1001.0, np.nan, 1002.0],
            "amount": [50.0, 60.0, 70.0],
        }
    )
    norm_float = normalize_dataset(df_float, keys=["transaction_id"], amount_col="amount")
    assert norm_float.null_key_count == 1
    assert norm_float.valid_key_df["transaction_id"].tolist() == ["1001", "1002"]

    # Excel loaded with dtype=str yields "1001.0" / "1002.00" strings
    df_str = pd.DataFrame(
        {
            "transaction_id": ["1001.0", " 1002.00 ", "TXN-1003.0"],
            "amount": ["50.00", "60.00", "70.00"],
        }
    )
    norm_str = normalize_dataset(df_str, keys=["transaction_id"], amount_col="amount")
    assert norm_str.df["transaction_id"].tolist() == ["1001", "1002", "TXN-1003.0"]


def test_normalize_empty_dataframe() -> None:
    df = pd.DataFrame(columns=["transaction_id", "amount"])
    norm = normalize_dataset(df, keys=["transaction_id"], amount_col="amount")
    assert norm.raw_row_count == 0
    assert norm.null_key_count == 0
    assert norm.invalid_amount_count == 0
    assert norm.valid_amount_sum == 0.0
    assert norm.data_quality_rows.empty


def test_normalize_missing_column_raises() -> None:
    df = pd.DataFrame({"transaction_id": ["T1"]})
    with pytest.raises(ValueError, match="missing column"):
        normalize_dataset(df, keys=["transaction_id"], amount_col="amount")
