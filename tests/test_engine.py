"""Unit tests for recon_checker.engine."""

from __future__ import annotations

import pandas as pd
import pytest

from recon_checker.config import AmountColumns, ReconConfig
from recon_checker.engine import reconcile
from recon_checker.normalizer import normalize_dataset


def _make_config(
    keys: list[str] | None = None,
    tolerance: float = 0.01,
    src_amt: str = "amount",
    tgt_amt: str = "amount",
) -> ReconConfig:
    return ReconConfig(
        keys=keys or ["transaction_id"],
        amount_column=AmountColumns(source=src_amt, target=tgt_amt),
        tolerance=tolerance,
    )


def test_all_matching_exact() -> None:
    cfg = _make_config()
    src_df = pd.DataFrame({"transaction_id": ["T1", "T2"], "amount": ["100.00", "250.50"]})
    tgt_df = pd.DataFrame({"transaction_id": [" t1 ", "T2"], "amount": ["$100.00", "250.50"]})

    res = reconcile(
        normalize_dataset(src_df, cfg.keys, "amount"),
        normalize_dataset(tgt_df, cfg.keys, "amount"),
        cfg,
    )
    assert len(res.matched) == 2
    assert len(res.amount_mismatches) == 0
    assert len(res.missing_in_target) == 0
    assert len(res.missing_in_source) == 0
    assert len(res.duplicates) == 0
    assert res.variance_bridge.unexplained_residual == pytest.approx(0.0)


def test_missing_in_both_sides_and_row_numbers() -> None:
    cfg = _make_config()
    src_df = pd.DataFrame({"transaction_id": ["T1", "T2"], "amount": [10.0, 20.0]})
    tgt_df = pd.DataFrame({"transaction_id": ["T2", "T3"], "amount": [20.0, 30.0]})

    res = reconcile(
        normalize_dataset(src_df, cfg.keys, "amount", dataset_label="SOURCE"),
        normalize_dataset(tgt_df, cfg.keys, "amount", dataset_label="TARGET"),
        cfg,
    )
    assert res.missing_in_target["transaction_id"].tolist() == ["T1"]
    assert res.missing_in_target["status"].tolist() == ["MISSING_IN_TARGET"]
    assert res.missing_in_target["source_row_number"].tolist() == [2]
    assert res.missing_in_source["transaction_id"].tolist() == ["T3"]
    assert res.missing_in_source["status"].tolist() == ["MISSING_IN_SOURCE"]
    assert res.missing_in_source["target_row_number"].tolist() == [3]
    assert len(res.matched) == 1
    assert res.variance_bridge.unexplained_residual == pytest.approx(0.0)


def test_unparseable_amounts_never_matched() -> None:
    cfg = _make_config()
    src_df = pd.DataFrame(
        {"transaction_id": ["T1", "T2", "T3"], "amount": ["100.00", "INVALID", "50.00"]}
    )
    tgt_df = pd.DataFrame(
        {"transaction_id": ["T1", "T2", "T3"], "amount": ["100.00", "200.00", "N/A"]}
    )

    res = reconcile(
        normalize_dataset(src_df, cfg.keys, "amount", dataset_label="SOURCE"),
        normalize_dataset(tgt_df, cfg.keys, "amount", dataset_label="TARGET"),
        cfg,
    )
    status_by_key = dict(zip(res.matched["transaction_id"], res.matched["match_status"]))
    assert status_by_key == {
        "T1": "MATCHED",
        "T2": "AMOUNT_UNPARSEABLE",
        "T3": "AMOUNT_UNPARSEABLE",
    }
    assert res.unparseable_amount_match_count == 2
    assert len(res.amount_mismatches) == 0
    assert len(res.data_quality) == 2
    assert res.variance_bridge.unexplained_residual == pytest.approx(0.0)


def test_tolerance_boundary_and_mismatches() -> None:
    cfg = _make_config(tolerance=0.01)
    src_df = pd.DataFrame(
        {"transaction_id": ["EXACT_BOUNDARY", "WITHIN", "OUTSIDE"], "amount": [100.01, 50.005, 200.00]}
    )
    tgt_df = pd.DataFrame(
        {"transaction_id": ["EXACT_BOUNDARY", "WITHIN", "OUTSIDE"], "amount": [100.00, 50.00, 200.02]}
    )

    res = reconcile(
        normalize_dataset(src_df, cfg.keys, "amount"),
        normalize_dataset(tgt_df, cfg.keys, "amount"),
        cfg,
    )
    assert len(res.matched) == 3
    assert res.amount_mismatches["transaction_id"].tolist() == ["OUTSIDE"]
    assert res.amount_mismatches["root_cause"].tolist() == ["TRUE_MISMATCH"]
    assert res.amount_mismatches["amount_diff"].iloc[0] == pytest.approx(-0.02)
    assert res.true_mismatch_count == 1
    assert res.variance_bridge.unexplained_residual == pytest.approx(0.0)


def test_all_mismatched() -> None:
    cfg = _make_config(tolerance=0.0)
    src_df = pd.DataFrame({"transaction_id": ["T1", "T2"], "amount": [100.0, 200.0]})
    tgt_df = pd.DataFrame({"transaction_id": ["T1", "T2"], "amount": [100.01, 199.0]})

    res = reconcile(
        normalize_dataset(src_df, cfg.keys, "amount"),
        normalize_dataset(tgt_df, cfg.keys, "amount"),
        cfg,
    )
    assert len(res.matched) == 2
    assert len(res.amount_mismatches) == 2
    assert res.true_mismatch_count == 2


def test_composite_keys_and_different_amount_columns() -> None:
    cfg = _make_config(
        keys=["transaction_id", "date"],
        src_amt="ledger_amt",
        tgt_amt="bank_amt",
    )
    src_df = pd.DataFrame(
        {
            "transaction_id": ["T1", "T1"],
            "date": ["2026-01-01", "2026-01-02"],
            "ledger_amt": [100.0, 150.0],
        }
    )
    tgt_df = pd.DataFrame(
        {
            "transaction_id": ["T1", "T1"],
            "date": ["2026-01-01", "2026-01-02"],
            "bank_amt": [100.0, 140.0],
        }
    )

    res = reconcile(
        normalize_dataset(src_df, cfg.keys, "ledger_amt", date_col="date"),
        normalize_dataset(tgt_df, cfg.keys, "bank_amt", date_col="date"),
        cfg,
    )
    assert len(res.matched) == 2
    assert len(res.amount_mismatches) == 1
    assert res.amount_mismatches["date"].iloc[0] == "2026-01-02"


def test_duplicates_root_cause_and_no_many_to_many_explosion() -> None:
    cfg = _make_config()
    # D1: duplicated on both sides summing equally -> MATCHED
    # D2: duplicated in source (50+50=100 vs 50) -> DUPLICATE_AFFECTED mismatch
    # M1: single on both sides with diff -> TRUE_MISMATCH
    src_df = pd.DataFrame(
        {"transaction_id": ["D1", "D1", "D2", "D2", "M1"], "amount": [50.0, 50.0, 50.0, 50.0, 10.0]}
    )
    tgt_df = pd.DataFrame(
        {"transaction_id": ["D1", "D1", "D2", "M1"], "amount": [50.0, 50.0, 50.0, 15.0]}
    )

    res = reconcile(
        normalize_dataset(src_df, cfg.keys, "amount", dataset_label="SOURCE"),
        normalize_dataset(tgt_df, cfg.keys, "amount", dataset_label="TARGET"),
        cfg,
    )
    assert len(res.matched) == 3  # D1, D2, M1
    assert len(res.amount_mismatches) == 2  # D2 and M1
    assert res.true_mismatch_count == 1
    assert res.duplicate_affected_mismatch_count == 1

    causes = dict(zip(res.amount_mismatches["transaction_id"], res.amount_mismatches["root_cause"]))
    assert causes == {"D2": "DUPLICATE_AFFECTED", "M1": "TRUE_MISMATCH"}
    src_dups = dict(zip(res.amount_mismatches["transaction_id"], res.amount_mismatches["source_dup_count"]))
    tgt_dups = dict(zip(res.amount_mismatches["transaction_id"], res.amount_mismatches["target_dup_count"]))
    assert src_dups == {"D2": 2, "M1": 1}
    assert tgt_dups == {"D2": 1, "M1": 1}

    assert res.variance_bridge.unexplained_residual == pytest.approx(0.0)


def test_variance_bridge_balances_across_all_exception_types() -> None:
    cfg = _make_config(tolerance=0.01)
    src_df = pd.DataFrame(
        {
            "transaction_id": ["OK", "TOL", "TRUE_MIS", "DUP", "DUP", "ONLY_SRC", "BAD_AMT", None],
            "amount": ["100.00", "50.00", "200.00", "40.00", "40.00", "75.00", "BAD", "25.00"],
        }
    )
    tgt_df = pd.DataFrame(
        {
            "transaction_id": ["OK", "TOL", "TRUE_MIS", "DUP", "ONLY_TGT", "BAD_AMT", ""],
            "amount": ["100.00", "50.005", "180.00", "40.00", "30.00", "12.00", "5.00"],
        }
    )

    res = reconcile(
        normalize_dataset(src_df, cfg.keys, "amount", dataset_label="SOURCE"),
        normalize_dataset(tgt_df, cfg.keys, "amount", dataset_label="TARGET"),
        cfg,
    )
    vb = res.variance_bridge
    assert vb.missing_in_target_amount == pytest.approx(75.0)
    assert vb.missing_in_source_amount == pytest.approx(30.0)
    assert vb.net_true_mismatch_diff == pytest.approx(20.0)
    assert vb.duplicate_effect == pytest.approx(40.0)
    assert vb.within_tolerance_diff == pytest.approx(-0.005)
    assert vb.invalid_and_null_row_effect == pytest.approx(-12.0 + (25.0 - 5.0))
    assert vb.unexplained_residual == pytest.approx(0.0)

    # Count proof identities
    s = res.source_summary
    t = res.target_summary
    assert s.raw_row_count - s.null_key_count == s.valid_key_row_count
    assert s.valid_key_row_count - s.duplicate_excess_rows == s.unique_key_count
    assert s.unique_key_count == len(res.matched) + len(res.missing_in_target)
    assert t.unique_key_count == len(res.matched) + len(res.missing_in_source)


def test_empty_datasets() -> None:
    cfg = _make_config()
    src_df = pd.DataFrame(columns=["transaction_id", "amount"])
    tgt_df = pd.DataFrame(columns=["transaction_id", "amount"])

    res = reconcile(
        normalize_dataset(src_df, cfg.keys, "amount"),
        normalize_dataset(tgt_df, cfg.keys, "amount"),
        cfg,
    )
    assert len(res.matched) == 0
    assert len(res.missing_in_target) == 0
    assert len(res.missing_in_source) == 0
    assert len(res.duplicates) == 0
    assert len(res.amount_mismatches) == 0
    assert len(res.data_quality) == 0
    assert res.variance_bridge.unexplained_residual == pytest.approx(0.0)


def test_null_keys_never_false_match() -> None:
    cfg = _make_config()
    src_df = pd.DataFrame({"transaction_id": [None, "T1"], "amount": [50.0, 100.0]})
    tgt_df = pd.DataFrame({"transaction_id": [None, "T1"], "amount": [99.0, 100.0]})

    res = reconcile(
        normalize_dataset(src_df, cfg.keys, "amount"),
        normalize_dataset(tgt_df, cfg.keys, "amount"),
        cfg,
    )
    assert len(res.matched) == 1
    assert res.matched["transaction_id"].tolist() == ["T1"]
    assert res.source_summary.null_key_count == 1
    assert res.target_summary.null_key_count == 1
