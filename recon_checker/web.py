"""FastAPI web backend and local server for the Reconciliation Checker dashboard."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import math
from pathlib import Path
import shutil
import time
from typing import Any
import uuid

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
import pandas as pd
import uvicorn
import yaml

from . import __version__
from .audit_log import configure_logging, get_peak_memory_mb, write_audit_record
from .cli import EXIT_CONTROLS_FAILED, EXIT_PASS
from .config import ConfigError, ReconConfig, load_config
from .controls import ControlResult, ControlStatus, run_all_controls
from .engine import ReconciliationResult, reconcile
from .loader import DataLoadError, compute_file_sha256, load_dataset
from .normalizer import normalize_dataset
from .report import export_csvs, export_excel

PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_DIR.parent
STATIC_DIR = PACKAGE_DIR / "static"
DEFAULT_RUNS_DIR = PROJECT_ROOT / "reports" / "ui_runs"
SAMPLE_DIR = PROJECT_ROOT / "data" / "sample"
EXAMPLE_CONFIG_PATH = PROJECT_ROOT / "config.example.yaml"

ALLOWED_EXTENSIONS = {".csv", ".xlsx", ".xlsm"}
PREVIEW_LIMIT = 250
MATCHED_PREVIEW_LIMIT = 100


def _sanitize_json_value(val: Any) -> Any:
    """Convert numpy/pandas scalars and non-finite floats into strict JSON-safe types."""
    if val is None:
        return None
    if isinstance(val, float):
        if not math.isfinite(val):
            return None
        return val
    if hasattr(val, "item"):
        try:
            scalar = val.item()
            if isinstance(scalar, float) and not math.isfinite(scalar):
                return None
            return scalar
        except Exception:
            return str(val)
    return val


def _df_to_preview(df: pd.DataFrame, limit: int = PREVIEW_LIMIT) -> dict[str, Any]:
    """Convert a DataFrame into a bounded, JSON-safe column + row preview."""
    total_rows = int(len(df))
    columns = [str(c) for c in df.columns]
    if total_rows == 0:
        return {"columns": columns, "rows": [], "total_rows": 0, "truncated": False}

    sub = df.iloc[:limit]
    clean = sub.where(pd.notna(sub), None)
    raw_rows = clean.to_dict(orient="records")
    safe_rows = [
        {str(k): _sanitize_json_value(v) for k, v in row.items()} for row in raw_rows
    ]
    return {
        "columns": columns,
        "rows": safe_rows,
        "total_rows": total_rows,
        "truncated": total_rows > limit,
    }


def _read_file_headers(path: Path) -> list[str]:
    """Read only header column names from CSV or XLSX without loading full data."""
    suffix = path.suffix.lower()
    if suffix == ".csv":
        df = pd.read_csv(path, nrows=0, dtype=str)
        return [str(c).strip() for c in df.columns]
    if suffix in {".xlsx", ".xlsm"}:
        df = pd.read_excel(path, engine="openpyxl", nrows=0, dtype=str)
        return [str(c).strip() for c in df.columns]
    raise DataLoadError(f"Unsupported extension '{suffix}'.")


def _build_chart_analytics(
    config: ReconConfig,
    result: ReconciliationResult,
    controls: list[ControlResult],
    matched_within_tol: int,
) -> dict[str, Any]:
    """Compute vectorized chart datasets for the executive dashboard."""
    outcome_breakdown = [
        {"key": "matched", "label": "Matched (Within Tol)", "count": matched_within_tol, "tab": "matched"},
        {"key": "true_mismatch", "label": "TRUE_MISMATCH", "count": result.true_mismatch_count, "tab": "amount_mismatches"},
        {"key": "dup_affected", "label": "DUPLICATE_AFFECTED", "count": result.duplicate_affected_mismatch_count, "tab": "amount_mismatches"},
        {"key": "missing_target", "label": "Missing in Target", "count": int(len(result.missing_in_target)), "tab": "missing_in_target"},
        {"key": "missing_source", "label": "Missing in Source", "count": int(len(result.missing_in_source)), "tab": "missing_in_source"},
        {"key": "unparseable", "label": "Unparseable Matched", "count": result.unparseable_amount_match_count, "tab": "data_quality"},
    ]

    pass_cnt = sum(1 for c in controls if c.status == ControlStatus.PASS)
    warn_cnt = sum(1 for c in controls if c.status == ControlStatus.WARNING)
    fail_cnt = sum(1 for c in controls if c.status == ControlStatus.FAIL)
    crit_fail_cnt = sum(1 for c in controls if c.critical and c.status == ControlStatus.FAIL)
    adv_fail_cnt = sum(1 for c in controls if not c.critical and c.status == ControlStatus.FAIL)
    controls_summary = {
        "total": len(controls),
        "pass": pass_cnt,
        "warning": warn_cnt,
        "fail": fail_cnt,
        "critical_fail": crit_fail_cnt,
        "advisory_fail": adv_fail_cnt,
        "pass_rate_pct": round((pass_cnt / max(1, len(controls))) * 100.0, 1),
    }

    # Mismatch magnitude buckets
    buckets_spec = [
        ("$0.01 – $10", 0.0, 10.0),
        ("$10 – $100", 10.0, 100.0),
        ("$100 – $1,000", 100.0, 1000.0),
        ("> $1,000", 1000.0, float("inf")),
    ]
    mismatch_buckets: list[dict[str, Any]] = []
    mm_df = result.amount_mismatches
    if not mm_df.empty and "abs_amount_diff" in mm_df.columns:
        abs_vals = mm_df["abs_amount_diff"].fillna(0.0)
        for label, lo, hi in buckets_spec:
            mask = (abs_vals > lo) & (abs_vals <= hi)
            mismatch_buckets.append(
                {
                    "label": label,
                    "count": int(mask.sum()),
                    "total_abs_diff": round(float(abs_vals.loc[mask].sum()), 2),
                }
            )
    else:
        for label, _, _ in buckets_spec:
            mismatch_buckets.append({"label": label, "count": 0, "total_abs_diff": 0.0})

    # Top individual variance drivers across mismatches and missing records
    top_candidates: list[dict[str, Any]] = []
    keys = config.keys
    if not mm_df.empty:
        top_mm = mm_df.nlargest(8, "abs_amount_diff")
        for _, row in top_mm.iterrows():
            key_label = " | ".join(str(row[k]) for k in keys if k in top_mm.columns)
            signed_val = _sanitize_json_value(row.get("amount_diff")) or 0.0
            abs_val = _sanitize_json_value(row.get("abs_amount_diff")) or 0.0
            top_candidates.append(
                {
                    "key_label": key_label,
                    "category": str(row.get("root_cause", "AMOUNT_MISMATCH")),
                    "signed_impact": round(float(signed_val), 2),
                    "abs_impact": round(float(abs_val), 2),
                    "tab": "amount_mismatches",
                }
            )

    src_amt_col = f"{config.canonical_amount_source}_source"
    tgt_amt_col = f"{config.canonical_amount_target}_target"
    if not result.missing_in_target.empty and src_amt_col in result.missing_in_target.columns:
        mit = result.missing_in_target.copy()
        mit["_abs_amt"] = mit[src_amt_col].abs().fillna(0.0)
        for _, row in mit.nlargest(6, "_abs_amt").iterrows():
            key_label = " | ".join(str(row[k]) for k in keys if k in mit.columns)
            amt = float(_sanitize_json_value(row.get(src_amt_col)) or 0.0)
            top_candidates.append(
                {
                    "key_label": key_label,
                    "category": "MISSING_IN_TARGET",
                    "signed_impact": round(amt, 2),
                    "abs_impact": round(abs(amt), 2),
                    "tab": "missing_in_target",
                }
            )

    if not result.missing_in_source.empty and tgt_amt_col in result.missing_in_source.columns:
        mis = result.missing_in_source.copy()
        mis["_abs_amt"] = mis[tgt_amt_col].abs().fillna(0.0)
        for _, row in mis.nlargest(6, "_abs_amt").iterrows():
            key_label = " | ".join(str(row[k]) for k in keys if k in mis.columns)
            amt = float(_sanitize_json_value(row.get(tgt_amt_col)) or 0.0)
            top_candidates.append(
                {
                    "key_label": key_label,
                    "category": "MISSING_IN_SOURCE",
                    "signed_impact": round(-amt, 2),
                    "abs_impact": round(abs(amt), 2),
                    "tab": "missing_in_source",
                }
            )

    top_candidates.sort(key=lambda item: item["abs_impact"], reverse=True)
    top_variances = top_candidates[:8]

    # Daily volume & mismatch trend (if date column available)
    daily_volume: list[dict[str, Any]] = []
    date_col_candidate: str | None = None
    if config.canonical_date_source:
        if config.canonical_date_source in result.matched.columns:
            date_col_candidate = config.canonical_date_source
        elif f"{config.canonical_date_source}_source" in result.matched.columns:
            date_col_candidate = f"{config.canonical_date_source}_source"

    if date_col_candidate and not result.matched.empty and src_amt_col in result.matched.columns:
        valid_dates = result.matched[date_col_candidate].notna()
        if bool(valid_dates.any()):
            sub = result.matched.loc[valid_dates, [date_col_candidate, src_amt_col, "match_status"]].copy()
            sub["_is_mismatch"] = sub["match_status"] != "MATCHED"
            grouped = (
                sub.groupby(date_col_candidate, sort=True)
                .agg(
                    matched_count=(src_amt_col, "size"),
                    mismatch_count=("_is_mismatch", "sum"),
                    total_amount=(src_amt_col, "sum"),
                )
                .reset_index()
            )
            if len(grouped) > 45:
                grouped = grouped.iloc[-45:]
            for _, row in grouped.iterrows():
                daily_volume.append(
                    {
                        "date": str(row[date_col_candidate]),
                        "matched_count": int(row["matched_count"]),
                        "mismatch_count": int(row["mismatch_count"]),
                        "total_amount": round(float(_sanitize_json_value(row["total_amount"]) or 0.0), 2),
                    }
                )

    return {
        "outcome_breakdown": outcome_breakdown,
        "controls_summary": controls_summary,
        "mismatch_buckets": mismatch_buckets,
        "top_variances": top_variances,
        "daily_volume": daily_volume,
    }


def _build_run_response(
    run_id: str,
    run_dir: Path,
    source_name: str,
    target_name: str,
    source_hash: str,
    target_hash: str,
    config_hash: str,
    config: ReconConfig,
    result: ReconciliationResult,
    controls: list[ControlResult],
    overall_status: ControlStatus,
    exit_code: int,
    stage_timings: dict[str, float],
    peak_mb: float,
    written_files: list[Path],
    include_matched: bool,
) -> dict[str, Any]:
    """Build complete JSON response payload for the web dashboard."""
    matched_within_tol = (
        int((result.matched["match_status"] == "MATCHED").sum())
        if not result.matched.empty
        else 0
    )

    output_hashes: dict[str, str] = {}
    downloads: dict[str, str] = {}
    for file_path in written_files:
        if file_path.exists() and file_path.is_file():
            output_hashes[file_path.name] = compute_file_sha256(file_path)
            downloads[file_path.name] = f"/api/runs/{run_id}/download/{file_path.name}"

    audit_log_file = run_dir / "recon_audit.log"
    if audit_log_file.exists():
        downloads[audit_log_file.name] = f"/api/runs/{run_id}/download/{audit_log_file.name}"

    src = result.source_summary
    tgt = result.target_summary

    return {
        "run_id": run_id,
        "overall_status": overall_status.value,
        "exit_code": exit_code,
        "versions": {
            "recon_checker": __version__,
            "pandas": pd.__version__,
        },
        "elapsed_seconds": round(stage_timings.get("total", 0.0), 4),
        "stage_timings_seconds": {k: round(v, 4) for k, v in stage_timings.items()},
        "peak_memory_mb": peak_mb,
        "inputs": {
            "source_name": source_name,
            "source_sha256": source_hash,
            "target_name": target_name,
            "target_sha256": target_hash,
            "config_sha256": config_hash,
        },
        "config_summary": {
            "keys": config.keys,
            "amount_column": asdict(config.amount_column),
            "date_column": asdict(config.date_column),
            "tolerance": config.tolerance,
            "case_mode": config.case_mode,
            "decimal_separator": config.decimal_separator,
            "thousands_separator": config.thousands_separator,
            "max_unmatched_pct": config.max_unmatched_pct,
            "max_mismatch_pct": config.max_mismatch_pct,
            "critical_controls": sorted(config.critical_controls),
        },
        "counts": {
            "matched_within_tol": matched_within_tol,
            "matched_total": int(len(result.matched)),
            "amount_mismatches_total": int(len(result.amount_mismatches)),
            "true_mismatches": result.true_mismatch_count,
            "duplicate_affected_mismatches": result.duplicate_affected_mismatch_count,
            "unparseable_matched": result.unparseable_amount_match_count,
            "missing_in_target": int(len(result.missing_in_target)),
            "missing_in_source": int(len(result.missing_in_source)),
            "duplicate_rows": int(len(result.duplicates)),
            "data_quality_rows": int(len(result.data_quality)),
        },
        "source_summary": asdict(src),
        "target_summary": asdict(tgt),
        "count_proof": {
            "source": {
                "raw": src.raw_row_count,
                "null_keys": src.null_key_count,
                "valid_keys": src.valid_key_row_count,
                "duplicate_excess": src.duplicate_excess_rows,
                "unique_keys": src.unique_key_count,
                "matched": int(len(result.matched)),
                "missing": int(len(result.missing_in_target)),
            },
            "target": {
                "raw": tgt.raw_row_count,
                "null_keys": tgt.null_key_count,
                "valid_keys": tgt.valid_key_row_count,
                "duplicate_excess": tgt.duplicate_excess_rows,
                "unique_keys": tgt.unique_key_count,
                "matched": int(len(result.matched)),
                "missing": int(len(result.missing_in_source)),
            },
        },
        "variance_bridge": {
            k: round(float(v), 4) for k, v in asdict(result.variance_bridge).items()
        },
        "charts": _build_chart_analytics(config, result, controls, matched_within_tol),
        "controls": [
            {
                "control_id": c.control_id,
                "name": c.name,
                "status": c.status.value,
                "critical": c.critical,
                "details": c.details,
                "metrics": {mk: _sanitize_json_value(mv) for mk, mv in c.metrics.items()},
            }
            for c in controls
        ],
        "previews": {
            "amount_mismatches": _df_to_preview(result.amount_mismatches),
            "missing_in_target": _df_to_preview(result.missing_in_target),
            "missing_in_source": _df_to_preview(result.missing_in_source),
            "duplicates": _df_to_preview(result.duplicates),
            "data_quality": _df_to_preview(result.data_quality),
            "matched": _df_to_preview(result.matched, limit=MATCHED_PREVIEW_LIMIT),
        },
        "include_matched": include_matched,
        "output_hashes": output_hashes,
        "downloads": downloads,
    }


def create_app(
    runs_dir: Path | None = None,
    sample_dir: Path | None = None,
    example_config_path: Path | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    resolved_runs_dir = runs_dir or DEFAULT_RUNS_DIR
    resolved_sample_dir = sample_dir or SAMPLE_DIR
    resolved_example_cfg = example_config_path or EXAMPLE_CONFIG_PATH

    app = FastAPI(
        title="Reconciliation Checker",
        version=__version__,
        description="Automated dataset reconciliation and audit controls platform.",
    )
    app.state.runs_dir = resolved_runs_dir
    app.state.sample_dir = resolved_sample_dir
    app.state.example_config_path = resolved_example_cfg

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        index_file = STATIC_DIR / "index.html"
        if not index_file.exists():
            raise HTTPException(status_code=404, detail="Frontend assets not found.")
        return HTMLResponse(index_file.read_text(encoding="utf-8"))

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        src_sample = resolved_sample_dir / "ledger_sample.csv"
        tgt_sample = resolved_sample_dir / "bank_sample.csv"
        src_clean = resolved_sample_dir / "ledger_clean.csv"
        tgt_clean = resolved_sample_dir / "bank_clean.csv"
        return {
            "status": "ok",
            "version": __version__,
            "sample_available": src_sample.exists() and tgt_sample.exists(),
            "clean_sample_available": src_clean.exists() and tgt_clean.exists(),
        }

    @app.get("/api/sample-config")
    def get_sample_config() -> dict[str, Any]:
        src_sample = resolved_sample_dir / "ledger_sample.csv"
        tgt_sample = resolved_sample_dir / "bank_sample.csv"
        src_clean = resolved_sample_dir / "ledger_clean.csv"
        tgt_clean = resolved_sample_dir / "bank_clean.csv"
        yaml_text = (
            resolved_example_cfg.read_text(encoding="utf-8")
            if resolved_example_cfg.exists()
            else ""
        )
        parsed = yaml.safe_load(yaml_text) if yaml_text else {}
        return {
            "config_yaml": yaml_text,
            "config_parsed": parsed,
            "sample_available": src_sample.exists() and tgt_sample.exists(),
            "clean_sample_available": src_clean.exists() and tgt_clean.exists(),
            "source_sample_name": src_sample.name,
            "target_sample_name": tgt_sample.name,
        }

    @app.post("/api/inspect-headers")
    async def inspect_headers(
        source_file: UploadFile | None = File(default=None),
        target_file: UploadFile | None = File(default=None),
        use_sample: bool = Form(default=False),
        sample_variant: str = Form(default="exceptions"),
    ) -> dict[str, Any]:
        if use_sample:
            suffix_name = "clean" if sample_variant == "clean" else "sample"
            src_path = resolved_sample_dir / f"ledger_{suffix_name}.csv"
            tgt_path = resolved_sample_dir / f"bank_{suffix_name}.csv"
            if not src_path.exists() or not tgt_path.exists():
                raise HTTPException(status_code=404, detail="Sample datasets not generated yet.")
            return {
                "source_columns": _read_file_headers(src_path),
                "target_columns": _read_file_headers(tgt_path),
                "source_name": src_path.name,
                "target_name": tgt_path.name,
            }

        temp_dir = resolved_runs_dir / f"_inspect_{uuid.uuid4().hex[:8]}"
        temp_dir.mkdir(parents=True, exist_ok=True)
        try:
            result_cols: dict[str, Any] = {}
            for label, up in [("source", source_file), ("target", target_file)]:
                if up and up.filename:
                    suffix = Path(up.filename).suffix.lower()
                    if suffix not in ALLOWED_EXTENSIONS:
                        raise HTTPException(
                            status_code=400,
                            detail=f"Unsupported extension '{suffix}' on {label}.",
                        )
                    dest = temp_dir / f"{label}{suffix}"
                    with dest.open("wb") as fh:
                        shutil.copyfileobj(up.file, fh)
                    result_cols[f"{label}_columns"] = _read_file_headers(dest)
                    result_cols[f"{label}_name"] = up.filename
            return result_cols
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    @app.post("/api/reconcile")
    async def run_reconciliation(
        source_file: UploadFile | None = File(default=None),
        target_file: UploadFile | None = File(default=None),
        use_sample: bool = Form(default=False),
        sample_variant: str = Form(default="exceptions"),
        config_yaml: str = Form(default=""),
        tolerance: str | None = Form(default=None),
        expected_source_sha256: str | None = Form(default=None),
        no_matched_sheet: bool = Form(default=False),
    ) -> dict[str, Any]:
        run_id = str(uuid.uuid4())
        run_dir = resolved_runs_dir / run_id
        inputs_dir = run_dir / "inputs"
        outputs_dir = run_dir / "outputs"
        inputs_dir.mkdir(parents=True, exist_ok=True)
        outputs_dir.mkdir(parents=True, exist_ok=True)

        audit_log_path = outputs_dir / "recon_audit.log"
        logger = configure_logging(log_level="INFO", log_file=audit_log_path)

        total_start = time.perf_counter()
        stage_timings: dict[str, float] = {}

        # Persist YAML config to run directory so config_sha256 & audit provenance are exact
        cfg_text = config_yaml.strip()
        if not cfg_text:
            if not resolved_example_cfg.exists():
                raise HTTPException(status_code=400, detail="Configuration YAML is required.")
            cfg_text = resolved_example_cfg.read_text(encoding="utf-8")

        config_path = run_dir / "config.yaml"
        config_path.write_text(cfg_text, encoding="utf-8")

        tol_override: float | None = None
        if tolerance is not None and str(tolerance).strip() != "":
            try:
                tol_override = float(tolerance)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"Invalid tolerance: {tolerance}") from exc

        try:
            config = load_config(config_path, tolerance_override=tol_override)
            config_hash = compute_file_sha256(config_path)
        except (ConfigError, DataLoadError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if use_sample:
            suffix_name = "clean" if sample_variant == "clean" else "sample"
            src_sample = resolved_sample_dir / f"ledger_{suffix_name}.csv"
            tgt_sample = resolved_sample_dir / f"bank_{suffix_name}.csv"
            if not src_sample.exists() or not tgt_sample.exists():
                raise HTTPException(
                    status_code=404,
                    detail=f"Sample datasets ({src_sample.name}) not found in data/sample/. Run generate_sample_data.py --clean first.",
                )
            source_path = inputs_dir / src_sample.name
            target_path = inputs_dir / tgt_sample.name
            shutil.copy2(src_sample, source_path)
            shutil.copy2(tgt_sample, target_path)
            source_name = src_sample.name
            target_name = tgt_sample.name
        else:
            if not source_file or not source_file.filename or not target_file or not target_file.filename:
                raise HTTPException(
                    status_code=400,
                    detail="Both source and target files are required unless 'use_sample' is enabled.",
                )
            src_suffix = Path(source_file.filename).suffix.lower()
            tgt_suffix = Path(target_file.filename).suffix.lower()
            if src_suffix not in ALLOWED_EXTENSIONS or tgt_suffix not in ALLOWED_EXTENSIONS:
                raise HTTPException(
                    status_code=400,
                    detail="Only .csv and .xlsx/.xlsm files are supported.",
                )
            source_name = Path(source_file.filename).name
            target_name = Path(target_file.filename).name
            source_path = inputs_dir / f"source_{source_name}"
            target_path = inputs_dir / f"target_{target_name}"
            with source_path.open("wb") as sfh:
                shutil.copyfileobj(source_file.file, sfh)
            with target_path.open("wb") as tfh:
                shutil.copyfileobj(target_file.file, tfh)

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
        except DataLoadError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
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
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        stage_timings["normalize"] = time.perf_counter() - t0

        t0 = time.perf_counter()
        result = reconcile(norm_source, norm_target, config)
        stage_timings["reconcile"] = time.perf_counter() - t0

        t0 = time.perf_counter()
        expected_sha = (
            expected_source_sha256.strip()
            if expected_source_sha256 and expected_source_sha256.strip()
            else None
        )
        controls, overall_status = run_all_controls(
            result=result,
            source_path=source_path,
            target_path=target_path,
            source_hash=source_hash,
            target_hash=target_hash,
            expected_source_sha256=expected_sha,
            critical_controls=config.critical_controls,
            max_unmatched_pct=config.max_unmatched_pct,
            max_mismatch_pct=config.max_mismatch_pct,
        )
        stage_timings["controls"] = time.perf_counter() - t0

        include_matched = not no_matched_sheet
        written_files: list[Path] = []

        t0 = time.perf_counter()
        xlsx_path = outputs_dir / "reconciliation_report.xlsx"
        export_excel(
            output_path=xlsx_path,
            result=result,
            controls=controls,
            overall_status=overall_status,
            include_matched=include_matched,
            source_label=source_name,
            target_label=target_name,
            source_hash=source_hash,
            target_hash=target_hash,
        )
        written_files.append(xlsx_path)
        csv_paths = export_csvs(
            output_dir=outputs_dir,
            result=result,
            controls=controls,
            include_matched=include_matched,
        )
        written_files.extend(csv_paths.values())
        stage_timings["report"] = time.perf_counter() - t0

        elapsed = time.perf_counter() - total_start
        stage_timings["total"] = elapsed
        peak_mb = get_peak_memory_mb()

        write_audit_record(
            logger=logger,
            source_path=source_path,
            target_path=target_path,
            source_hash=source_hash,
            target_hash=target_hash,
            config_path=config_path,
            config=config,
            result=result,
            controls=controls,
            overall_status=overall_status,
            elapsed_seconds=elapsed,
            run_id=run_id,
            config_hash=config_hash,
            output_files=written_files,
            stage_timings=stage_timings,
            peak_memory_mb=peak_mb,
        )

        exit_code = EXIT_CONTROLS_FAILED if overall_status == ControlStatus.FAIL else EXIT_PASS
        payload = _build_run_response(
            run_id=run_id,
            run_dir=outputs_dir,
            source_name=source_name,
            target_name=target_name,
            source_hash=source_hash,
            target_hash=target_hash,
            config_hash=config_hash,
            config=config,
            result=result,
            controls=controls,
            overall_status=overall_status,
            exit_code=exit_code,
            stage_timings=stage_timings,
            peak_mb=peak_mb,
            written_files=written_files,
            include_matched=include_matched,
        )

        summary_file = run_dir / "ui_summary.json"
        summary_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return payload

    @app.get("/api/runs")
    def list_runs() -> list[dict[str, Any]]:
        if not resolved_runs_dir.exists():
            return []
        entries: list[dict[str, Any]] = []
        for summary_file in resolved_runs_dir.glob("*/ui_summary.json"):
            try:
                data = json.loads(summary_file.read_text(encoding="utf-8"))
                entries.append(
                    {
                        "run_id": data["run_id"],
                        "overall_status": data["overall_status"],
                        "exit_code": data["exit_code"],
                        "source_name": data["inputs"]["source_name"],
                        "target_name": data["inputs"]["target_name"],
                        "elapsed_seconds": data["elapsed_seconds"],
                        "source_rows": data["source_summary"]["raw_row_count"],
                        "target_rows": data["target_summary"]["raw_row_count"],
                        "mtime": summary_file.stat().st_mtime,
                    }
                )
            except Exception:
                continue
        entries.sort(key=lambda item: item["mtime"], reverse=True)
        return entries[:20]

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        try:
            uuid.UUID(run_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid run_id format.") from exc
        summary_file = resolved_runs_dir / run_id / "ui_summary.json"
        if not summary_file.exists():
            raise HTTPException(status_code=404, detail="Run not found.")
        return dict(json.loads(summary_file.read_text(encoding="utf-8")))

    @app.get("/api/runs/{run_id}/download/{filename}")
    def download_artifact(run_id: str, filename: str) -> FileResponse:
        try:
            uuid.UUID(run_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid run_id format.") from exc

        outputs_dir = (resolved_runs_dir / run_id / "outputs").resolve()
        candidate = (outputs_dir / Path(filename).name).resolve()
        if candidate.parent != outputs_dir or not candidate.exists() or not candidate.is_file():
            raise HTTPException(status_code=404, detail="Artifact not found.")

        return FileResponse(path=candidate, filename=candidate.name)

    return app


app = create_app()


def main() -> None:
    """Launch the Reconciliation Checker web UI server."""
    parser = argparse.ArgumentParser(description="Run Reconciliation Checker Web UI.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=8000, help="Bind port (default: 8000).")
    args = parser.parse_args()
    uvicorn.run("recon_checker.web:app", host=args.host, port=args.port, reload=False)


if __name__ == "__main__":
    main()
