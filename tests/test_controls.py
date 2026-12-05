"""Unit tests for recon_checker.controls."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from recon_checker.config import AmountColumns, DEFAULT_CRITICAL_CONTROLS, ReconConfig
from recon_checker.controls import (
    ControlStatus,
    check_amount_mismatches,
    check_control_total,
    check_duplicate_keys,
    check_file_integrity,
    check_invalid_amounts,
    check_null_keys,
    check_record_count,
    check_unmatched_records,
    evaluate_overall_status,
    run_all_controls,
)
from recon_checker.engine import reconcile
from recon_checker.loader import compute_file_sha256
from recon_checker.normalizer import normalize_dataset


def test_c1_record_count() -> None:
    c1 = check_record_count(100, 100)
    assert c1.status == ControlStatus.PASS
    assert c1.critical is False
    assert check_record_count(100, 99).status == ControlStatus.FAIL
    assert check_record_count(0, 0).status == ControlStatus.WARNING


def test_c2_control_total() -> None:
    assert check_control_total(1000.01, 1000.00, tolerance=0.01).status == ControlStatus.PASS
    assert check_control_total(1000.05, 1000.00, tolerance=0.01).status == ControlStatus.FAIL


def test_c3_null_keys() -> None:
    assert check_null_keys(0, 0).status == ControlStatus.PASS
    assert check_null_keys(1, 0).status == ControlStatus.FAIL
    assert check_null_keys(0, 2).status == ControlStatus.FAIL


def test_c4_invalid_amounts() -> None:
    assert check_invalid_amounts(0, 0).status == ControlStatus.PASS
    assert check_invalid_amounts(0, 1).status == ControlStatus.FAIL


def test_c5_duplicate_keys() -> None:
    c5 = check_duplicate_keys(0, 0)
    assert c5.status == ControlStatus.PASS
    assert c5.critical is False
    assert check_duplicate_keys(2, 0, source_dup_keys=1).status == ControlStatus.FAIL


def test_c6_unmatched_records_and_warning_band() -> None:
    assert check_unmatched_records(0, 0).status == ControlStatus.PASS
    assert check_unmatched_records(1, 0).status == ControlStatus.FAIL

    warn = check_unmatched_records(1, 0, total_unique_keys=200, max_unmatched_pct=1.0)
    assert warn.status == ControlStatus.WARNING

    fail = check_unmatched_records(5, 0, total_unique_keys=200, max_unmatched_pct=1.0)
    assert fail.status == ControlStatus.FAIL


def test_c7_amount_mismatches_only_true_mismatch_and_warning_band() -> None:
    assert check_amount_mismatches(0, tolerance=0.01, duplicate_affected_count=10).status == ControlStatus.PASS
    assert check_amount_mismatches(2, tolerance=0.01).status == ControlStatus.FAIL

    warn = check_amount_mismatches(
        1, tolerance=0.01, matched_count=200, max_mismatch_pct=1.0
    )
    assert warn.status == ControlStatus.WARNING

    fail = check_amount_mismatches(
        5, tolerance=0.01, matched_count=200, max_mismatch_pct=1.0
    )
    assert fail.status == ControlStatus.FAIL


def test_c8_file_integrity_checks(tmp_path: Path) -> None:
    src = tmp_path / "src.csv"
    tgt = tmp_path / "tgt.csv"
    src.write_text("transaction_id,amount\nT1,10.00\n", encoding="utf-8")
    tgt.write_text("transaction_id,amount\nT1,10.0\n", encoding="utf-8")

    src_sha = compute_file_sha256(src)
    res = check_file_integrity(source_path=src, target_path=tgt, expected_source_sha256=src_sha)
    assert res.status == ControlStatus.PASS

    # Wrong expected SHA-256 -> FAIL
    wrong_sha = check_file_integrity(
        source_path=src, target_path=tgt, expected_source_sha256="0" * 64
    )
    assert wrong_sha.status == ControlStatus.FAIL

    # Identical files -> FAIL
    same = tmp_path / "same.csv"
    same.write_text("transaction_id,amount\nT1,10.00\n", encoding="utf-8")
    identical_res = check_file_integrity(source_path=src, target_path=same)
    assert identical_res.status == ControlStatus.FAIL

    # Empty 0-byte file -> FAIL
    empty_file = tmp_path / "empty.csv"
    empty_file.write_text("", encoding="utf-8")
    empty_res = check_file_integrity(source_path=empty_file, target_path=tgt)
    assert empty_res.status == ControlStatus.FAIL

    # 0-row dataset -> FAIL
    zero_row_res = check_file_integrity(
        source_path=src, target_path=tgt, source_row_count=0, target_row_count=1
    )
    assert zero_row_res.status == ControlStatus.FAIL

    missing_res = check_file_integrity(source_path=tmp_path / "missing.csv", target_path=tgt)
    assert missing_res.status == ControlStatus.FAIL

    in_mem = check_file_integrity()
    assert in_mem.status == ControlStatus.WARNING


def test_default_critical_controls_and_overall_status() -> None:
    assert "C1" not in DEFAULT_CRITICAL_CONTROLS
    assert "C5" not in DEFAULT_CRITICAL_CONTROLS

    c_pass = check_control_total(10.0, 10.0, critical=True)
    c_c1_fail = check_record_count(10, 9, critical=False)
    assert evaluate_overall_status([c_pass, c_c1_fail]) == ControlStatus.WARNING

    c_crit_fail = check_unmatched_records(2, 0, critical=True)
    assert evaluate_overall_status([c_pass, c_crit_fail]) == ControlStatus.FAIL
    assert evaluate_overall_status([c_pass]) == ControlStatus.PASS


def test_run_all_controls_end_to_end(tmp_path: Path) -> None:
    src = tmp_path / "src.csv"
    tgt = tmp_path / "tgt.csv"
    src.write_text("transaction_id,amount\nT1,100.00\nT2,200.00\n", encoding="utf-8")
    tgt.write_text("transaction_id,amount\nT1,100.0\nT2,200.0\n", encoding="utf-8")

    cfg = ReconConfig(
        keys=["transaction_id"],
        amount_column=AmountColumns(source="amount", target="amount"),
        tolerance=0.01,
    )
    res = reconcile(
        normalize_dataset(pd.read_csv(src), cfg.keys, "amount"),
        normalize_dataset(pd.read_csv(tgt), cfg.keys, "amount"),
        cfg,
    )
    controls, overall = run_all_controls(res, source_path=src, target_path=tgt)
    assert len(controls) == 8
    assert overall == ControlStatus.PASS
    assert all(c.status == ControlStatus.PASS for c in controls)
