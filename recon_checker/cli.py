"""Command-line interface for Reconciliation Checker."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
import time
from typing import Sequence
import uuid

from .audit_log import configure_logging, get_peak_memory_mb, write_audit_record
from .config import ConfigError, load_config
from .controls import ControlStatus, run_all_controls
from .engine import reconcile
from .loader import DataLoadError, compute_file_sha256, load_dataset
from .normalizer import normalize_dataset
from .report import export_csvs, export_excel, format_console_summary

EXIT_PASS = 0
EXIT_CONTROLS_FAILED = 1
EXIT_CONFIG_OR_DATA_ERROR = 2


def build_parser() -> argparse.ArgumentParser:
    """Create and configure the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="recon_checker",
        description="Automated dataset reconciliation and audit control checker.",
    )
    parser.add_argument(
        "--source",
        required=True,
        help="Path to the source dataset (.csv or .xlsx), e.g. internal ledger.",
    )
    parser.add_argument(
        "--target",
        required=True,
        help="Path to the target dataset (.csv or .xlsx), e.g. bank statement.",
    )
    parser.add_argument(
        "--config",
        required=True,
        help="Path to the YAML reconciliation configuration file.",
    )
    parser.add_argument(
        "--output",
        default="reports/",
        help="Output directory for reports and audit log (default: reports/).",
    )
    parser.add_argument(
        "--tolerance",
        type=float,
        default=None,
        help="Override amount tolerance from config (e.g. 0.01).",
    )
    parser.add_argument(
        "--expected-source-sha256",
        default=None,
        help="Optional expected SHA-256 hex digest for the source file (verified by C8).",
    )
    parser.add_argument(
        "--no-matched-sheet",
        action="store_true",
        help="Exclude the Matched sheet/CSV from outputs (recommended for large datasets).",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Console logging verbosity (default: INFO).",
    )
    parser.add_argument(
        "--format",
        default="both",
        choices=["xlsx", "csv", "both"],
        help="Report output format: xlsx, csv, or both (default: both).",
    )
    return parser


def run_cli(argv: Sequence[str] | None = None) -> int:
    """Execute the full reconciliation pipeline and return exit code (0=pass, 1=fail, 2=error)."""
    parser = build_parser()
    args = parser.parse_args(argv)

    run_id = str(uuid.uuid4())
    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)
    audit_log_path = output_dir / "recon_audit.log"
    logger = configure_logging(log_level=args.log_level, log_file=audit_log_path)

    total_start = time.perf_counter()
    stage_timings: dict[str, float] = {}

    try:
        config = load_config(args.config, tolerance_override=args.tolerance)
        config_hash = compute_file_sha256(args.config)
    except (ConfigError, DataLoadError, OSError) as exc:
        logger.error("Configuration error (run_id=%s): %s", run_id, exc)
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_CONFIG_OR_DATA_ERROR

    source_path = Path(args.source)
    target_path = Path(args.target)

    src_required = list(
        dict.fromkeys(
            [
                *config.keys,
                config.canonical_amount_source,
                *([config.canonical_date_source] if config.canonical_date_source else []),
            ]
        )
    )
    tgt_required = list(
        dict.fromkeys(
            [
                *config.keys,
                config.canonical_amount_target,
                *([config.canonical_date_target] if config.canonical_date_target else []),
            ]
        )
    )

    t0 = time.perf_counter()
    try:
        source_hash = compute_file_sha256(source_path)
        target_hash = compute_file_sha256(target_path)

        raw_source = load_dataset(
            source_path,
            rename_map=config.column_mappings.source,
            required_columns=src_required,
            chunk_size=config.chunk_size,
            dataset_label="Source",
        )
        raw_target = load_dataset(
            target_path,
            rename_map=config.column_mappings.target,
            required_columns=tgt_required,
            chunk_size=config.chunk_size,
            dataset_label="Target",
        )
    except (DataLoadError, OSError) as exc:
        logger.error("Data load error (run_id=%s): %s", run_id, exc)
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_CONFIG_OR_DATA_ERROR
    stage_timings["load"] = time.perf_counter() - t0

    t0 = time.perf_counter()
    try:
        norm_source = normalize_dataset(
            raw_source,
            keys=config.keys,
            amount_col=config.canonical_amount_source,
            date_col=config.canonical_date_source,
            case_mode=config.case_mode,
            dataset_label="SOURCE",
            decimal_separator=config.decimal_separator,
            thousands_separator=config.thousands_separator,
        )
        norm_target = normalize_dataset(
            raw_target,
            keys=config.keys,
            amount_col=config.canonical_amount_target,
            date_col=config.canonical_date_target,
            case_mode=config.case_mode,
            dataset_label="TARGET",
            decimal_separator=config.decimal_separator,
            thousands_separator=config.thousands_separator,
        )
    except ValueError as exc:
        logger.error("Normalization error (run_id=%s): %s", run_id, exc)
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_CONFIG_OR_DATA_ERROR
    stage_timings["normalize"] = time.perf_counter() - t0

    t0 = time.perf_counter()
    result = reconcile(norm_source, norm_target, config)
    stage_timings["reconcile"] = time.perf_counter() - t0

    t0 = time.perf_counter()
    controls, overall_status = run_all_controls(
        result=result,
        source_path=source_path,
        target_path=target_path,
        source_hash=source_hash,
        target_hash=target_hash,
        expected_source_sha256=args.expected_source_sha256,
        critical_controls=config.critical_controls,
        max_unmatched_pct=config.max_unmatched_pct,
        max_mismatch_pct=config.max_mismatch_pct,
    )
    stage_timings["controls"] = time.perf_counter() - t0

    include_matched = not args.no_matched_sheet
    written_outputs: list[Path] = []

    t0 = time.perf_counter()
    if args.format in {"xlsx", "both"}:
        xlsx_path = output_dir / "reconciliation_report.xlsx"
        export_excel(
            output_path=xlsx_path,
            result=result,
            controls=controls,
            overall_status=overall_status,
            include_matched=include_matched,
            source_label=str(source_path),
            target_label=str(target_path),
            source_hash=source_hash,
            target_hash=target_hash,
        )
        written_outputs.append(xlsx_path)
        logger.info("Excel report written to %s", xlsx_path)

    if args.format in {"csv", "both"}:
        csv_paths = export_csvs(
            output_dir=output_dir,
            result=result,
            controls=controls,
            include_matched=include_matched,
        )
        written_outputs.extend(csv_paths.values())
        logger.info("CSV exports written: %s", ", ".join(str(p) for p in csv_paths.values()))
    stage_timings["report"] = time.perf_counter() - t0

    elapsed = time.perf_counter() - total_start
    stage_timings["total"] = elapsed
    peak_mb = get_peak_memory_mb()

    logger.info(
        "Stage timings (s): load=%.3f normalize=%.3f reconcile=%.3f controls=%.3f report=%.3f total=%.3f | peak_mem=%.2f MB",
        stage_timings["load"],
        stage_timings["normalize"],
        stage_timings["reconcile"],
        stage_timings["controls"],
        stage_timings["report"],
        stage_timings["total"],
        peak_mb,
    )

    write_audit_record(
        logger=logger,
        source_path=source_path,
        target_path=target_path,
        source_hash=source_hash,
        target_hash=target_hash,
        config_path=args.config,
        config=config,
        result=result,
        controls=controls,
        overall_status=overall_status,
        elapsed_seconds=elapsed,
        run_id=run_id,
        config_hash=config_hash,
        output_files=written_outputs,
        stage_timings=stage_timings,
        peak_memory_mb=peak_mb,
    )

    summary_text = format_console_summary(
        result=result,
        controls=controls,
        overall_status=overall_status,
        elapsed_seconds=elapsed,
    )
    print(summary_text)
    print(f"Run ID    : {run_id}")
    print(f"Peak Mem  : {peak_mb:.2f} MB")
    print(f"Audit log : {audit_log_path}")

    return EXIT_CONTROLS_FAILED if overall_status == ControlStatus.FAIL else EXIT_PASS


def main() -> None:
    """Console script entry point."""
    sys.exit(run_cli())
