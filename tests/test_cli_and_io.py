"""Tests for config loading, file I/O, reports, manifest accuracy, and CLI exit codes."""

from __future__ import annotations

import json
from pathlib import Path
import re

import openpyxl
import pandas as pd
import pytest

from generate_sample_data import generate_datasets
from recon_checker.cli import EXIT_CONFIG_OR_DATA_ERROR, EXIT_CONTROLS_FAILED, EXIT_PASS, run_cli
from recon_checker.config import ConfigError, load_config
from recon_checker.loader import DataLoadError, load_dataset
from recon_checker.report import export_excel, sanitize_cell_value


def test_config_errors(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "missing.yaml")

    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text("keys: [\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="Failed to parse YAML"):
        load_config(bad_yaml)

    missing_amt = tmp_path / "no_amt.yaml"
    missing_amt.write_text("keys: [id]\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="amount_column"):
        load_config(missing_amt)

    neg_tol = tmp_path / "neg_tol.yaml"
    neg_tol.write_text("keys: [id]\namount_column: amount\ntolerance: -1\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="tolerance"):
        load_config(neg_tol)

    bad_sep = tmp_path / "bad_sep.yaml"
    bad_sep.write_text(
        "keys: [id]\namount_column: amount\ndecimal_separator: ','\nthousands_separator: ','\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="distinct"):
        load_config(bad_sep)


def test_load_missing_file_and_missing_column(tmp_path: Path) -> None:
    with pytest.raises(DataLoadError, match="not found"):
        load_dataset(tmp_path / "missing.csv")

    csv_path = tmp_path / "sample.csv"
    csv_path.write_text("id,val\n1,10\n", encoding="utf-8")
    with pytest.raises(DataLoadError, match="missing required column"):
        load_dataset(csv_path, required_columns=["id", "amount"])


def test_cli_exit_codes_0_1_2_and_audit_fields(tmp_path: Path) -> None:
    src_xlsx = tmp_path / "ledger.xlsx"
    tgt_xlsx = tmp_path / "bank.xlsx"

    pd.DataFrame({"txn_id": ["T1", "T2"], "amt": ["$100.00", "200.00"]}).to_excel(
        src_xlsx, index=False
    )
    pd.DataFrame({"ref": ["t1", "t2"], "bank_amt": ["100.00", "200.00"]}).to_excel(
        tgt_xlsx, index=False
    )

    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        """
keys:
  - transaction_id
amount_column:
  source: amt
  target: bank_amt
column_mappings:
  source:
    txn_id: transaction_id
  target:
    ref: transaction_id
""",
        encoding="utf-8",
    )

    # Exit code 2 for missing config or missing input file
    assert (
        run_cli(
            [
                "--source",
                str(src_xlsx),
                "--target",
                str(tgt_xlsx),
                "--config",
                str(tmp_path / "does_not_exist.yaml"),
                "--output",
                str(tmp_path / "out_err_cfg"),
            ]
        )
        == EXIT_CONFIG_OR_DATA_ERROR
    )
    assert (
        run_cli(
            [
                "--source",
                str(tmp_path / "missing.csv"),
                "--target",
                str(tgt_xlsx),
                "--config",
                str(cfg_path),
                "--output",
                str(tmp_path / "out_err_data"),
            ]
        )
        == EXIT_CONFIG_OR_DATA_ERROR
    )

    # Exit code 0 when all controls pass
    pass_out = tmp_path / "out_pass"
    code = run_cli(
        [
            "--source",
            str(src_xlsx),
            "--target",
            str(tgt_xlsx),
            "--config",
            str(cfg_path),
            "--output",
            str(pass_out),
            "--format",
            "both",
        ]
    )
    assert code == EXIT_PASS
    assert (pass_out / "reconciliation_report.xlsx").exists()
    assert (pass_out / "recon_audit.log").exists()
    assert (pass_out / "controls.csv").exists()
    assert (pass_out / "data_quality.csv").exists()

    wb = openpyxl.load_workbook(pass_out / "reconciliation_report.xlsx")
    assert set(wb.sheetnames) == {
        "Summary",
        "Controls",
        "Missing_in_Target",
        "Missing_in_Source",
        "Duplicates",
        "Amount_Mismatches",
        "Data_Quality",
        "Matched",
    }

    # Verify audit log metadata (run_id, versions, config_sha256, output_hashes, timings, memory)
    log_text = (pass_out / "recon_audit.log").read_text(encoding="utf-8")
    match = re.search(r"AUDIT_RECORD (\{.*\})", log_text)
    assert match is not None
    audit = json.loads(match.group(1))
    assert audit["run_id"]
    assert "recon_checker" in audit["versions"]
    assert "python" in audit["versions"]
    assert "pandas" in audit["versions"]
    assert len(audit["config"]["config_sha256"]) == 64
    assert "reconciliation_report.xlsx" in audit["output_hashes"]
    assert "load" in audit["stage_timings_seconds"]
    assert isinstance(audit["peak_memory_mb"], (int, float))

    # Exit code 1 when controls fail, and --no-matched-sheet omits Matched tab
    pd.DataFrame({"ref": ["t1", "t2"], "bank_amt": ["100.00", "250.00"]}).to_excel(
        tgt_xlsx, index=False
    )
    fail_out = tmp_path / "out_fail"
    fail_code = run_cli(
        [
            "--source",
            str(src_xlsx),
            "--target",
            str(tgt_xlsx),
            "--config",
            str(cfg_path),
            "--output",
            str(fail_out),
            "--no-matched-sheet",
            "--format",
            "xlsx",
        ]
    )
    assert fail_code == EXIT_CONTROLS_FAILED
    wb_fail = openpyxl.load_workbook(fail_out / "reconciliation_report.xlsx")
    assert "Matched" not in wb_fail.sheetnames


def test_formula_injection_sanitization_and_overflow_fallback(tmp_path: Path) -> None:
    assert sanitize_cell_value("=CMD()") == "'=CMD()"
    assert sanitize_cell_value("+1+1") == "'+1+1"
    assert sanitize_cell_value("-1+1") == "'-1+1"
    assert sanitize_cell_value("@SUM(A1)") == "'@SUM(A1)"
    assert sanitize_cell_value(-123.45) == -123.45

    src_csv = tmp_path / "src.csv"
    tgt_csv = tmp_path / "tgt.csv"
    pd.DataFrame(
        {
            "transaction_id": ["=EVIL1", "OK1", "MISS1", "MISS2", "MISS3"],
            "amount": ["10.00", "20.00", "30.00", "40.00", "50.00"],
        }
    ).to_csv(src_csv, index=False)
    pd.DataFrame(
        {
            "transaction_id": ["=EVIL1", "OK1"],
            "amount": ["10.00", "20.00"],
        }
    ).to_csv(tgt_csv, index=False)

    cfg = load_config(
        tmp_path / "cfg.yaml"
        if False
        else (
            lambda p: (
                p.write_text("keys: [transaction_id]\namount_column: amount\n", encoding="utf-8"),
                p,
            )[1]
        )(tmp_path / "cfg.yaml")
    )

    from recon_checker.controls import run_all_controls
    from recon_checker.engine import reconcile
    from recon_checker.normalizer import normalize_dataset

    res = reconcile(
        normalize_dataset(load_dataset(src_csv), cfg.keys, "amount"),
        normalize_dataset(load_dataset(tgt_csv), cfg.keys, "amount"),
        cfg,
    )
    controls, overall = run_all_controls(res, source_path=src_csv, target_path=tgt_csv)

    xlsx_out = tmp_path / "overflow.xlsx"
    export_excel(
        xlsx_out,
        result=res,
        controls=controls,
        overall_status=overall,
        include_matched=True,
        exception_row_limit=2,  # Trigger overflow on Missing_in_Target (3 rows)
    )
    assert (tmp_path / "missing_in_target.csv").exists()
    wb = openpyxl.load_workbook(xlsx_out)
    assert wb["Matched"].cell(row=2, column=1).value == "'=EVIL1"
    assert "exceeds 2" in str(wb["Missing_in_Target"].cell(row=2, column=1).value)
    summary_text = " ".join(
        str(c.value) for row in wb["Summary"].iter_rows() for c in row if c.value is not None
    )
    assert "Missing_in_Target" in summary_text


def test_sample_manifest_matches_reconciliation_findings_exactly(tmp_path: Path) -> None:
    sample_dir = tmp_path / "sample"
    out_dir = tmp_path / "reports"
    src_path, tgt_path, manifest_path = generate_datasets(sample_dir, num_rows=1_000, seed=42)
    assert manifest_path is not None
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    repo_cfg = Path(__file__).resolve().parent.parent / "config.example.yaml"
    code = run_cli(
        [
            "--source",
            str(src_path),
            "--target",
            str(tgt_path),
            "--config",
            str(repo_cfg),
            "--output",
            str(out_dir),
            "--format",
            "csv",
        ]
    )
    assert code == EXIT_CONTROLS_FAILED

    def _key_set(df: pd.DataFrame) -> set[tuple[str, str]]:
        return set(zip(df["transaction_id"].astype(str), df["date"].astype(str)))

    def _manifest_set(items: list[dict[str, str]]) -> set[tuple[str, str]]:
        return {(it["transaction_id"], it["date"]) for it in items}

    mit_df = pd.read_csv(out_dir / "missing_in_target.csv")
    mis_df = pd.read_csv(out_dir / "missing_in_source.csv")
    dup_df = pd.read_csv(out_dir / "duplicates.csv")
    mm_df = pd.read_csv(out_dir / "amount_mismatches.csv")
    dq_df = pd.read_csv(out_dir / "data_quality.csv")
    matched_df = pd.read_csv(out_dir / "matched.csv")

    assert _key_set(mit_df) == _manifest_set(manifest["missing_in_target"])
    assert _key_set(mis_df) == _manifest_set(manifest["missing_in_source"])

    true_mm = mm_df[mm_df["root_cause"] == "TRUE_MISMATCH"]
    dup_mm = mm_df[mm_df["root_cause"] == "DUPLICATE_AFFECTED"]
    assert _key_set(true_mm) == _manifest_set(manifest["true_mismatches"])
    assert _key_set(dup_mm) == _manifest_set(manifest["duplicate_affected_mismatches"])

    assert len(dup_df) == manifest["duplicates"]["expected_duplicate_rows"]
    assert _key_set(dup_df[dup_df["dataset"] == "SOURCE"]) == _manifest_set(
        manifest["duplicates"]["source_keys"]
    )
    assert _key_set(dup_df[dup_df["dataset"] == "TARGET"]) == _manifest_set(
        manifest["duplicates"]["target_keys"]
    )

    within_tol_keys = _manifest_set(manifest["within_tolerance"])
    matched_ok_keys = _key_set(matched_df[matched_df["match_status"] == "MATCHED"])
    assert within_tol_keys.issubset(matched_ok_keys)

    unparseable_df = matched_df[matched_df["match_status"] == "AMOUNT_UNPARSEABLE"]
    expected_bad_amt_keys = _manifest_set(
        manifest["invalid_amounts"]["source"] + manifest["invalid_amounts"]["target"]
    )
    assert _key_set(unparseable_df) == expected_bad_amt_keys

    null_dq = dq_df[dq_df["issue_type"] == "NULL_KEY"]
    assert sorted(null_dq[null_dq["dataset"] == "SOURCE"]["row_number"].tolist()) == manifest[
        "null_keys"
    ]["source_row_numbers"]
    assert sorted(null_dq[null_dq["dataset"] == "TARGET"]["row_number"].tolist()) == manifest[
        "null_keys"
    ]["target_row_numbers"]

    invalid_dq = dq_df[dq_df["issue_type"] == "INVALID_AMOUNT"]
    assert len(invalid_dq) == manifest["invalid_amounts"]["total_count"]
