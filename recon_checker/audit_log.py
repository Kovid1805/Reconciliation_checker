"""Structured audit logging, stage timings, peak memory, and provenance hashes."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import platform
import sys
from typing import Any
import uuid

import pandas as pd

from . import __version__
from .config import ReconConfig
from .controls import ControlResult, ControlStatus
from .engine import ReconciliationResult
from .loader import compute_file_sha256


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def get_peak_memory_mb() -> float:
    """Return peak process working set / RSS memory in megabytes."""
    if sys.platform == "win32":
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            kernel32.K32GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(_PROCESS_MEMORY_COUNTERS),
                wintypes.DWORD,
            ]
            kernel32.K32GetProcessMemoryInfo.restype = wintypes.BOOL

            counters = _PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS)
            handle = kernel32.GetCurrentProcess()
            if kernel32.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return round(counters.PeakWorkingSetSize / (1024 * 1024), 2)
        except Exception:
            return 0.0
    else:
        try:
            import resource

            rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            divisor = 1024 * 1024 if sys.platform == "darwin" else 1024
            return round(rss_kb / divisor, 2)
        except Exception:
            return 0.0
    return 0.0


def configure_logging(
    log_level: str = "INFO",
    log_file: str | Path | None = None,
) -> logging.Logger:
    """Configure logger for console output and optional audit log file."""
    level = getattr(logging, log_level.upper(), logging.INFO)
    root_logger = logging.getLogger("recon_checker")
    root_logger.setLevel(level)
    root_logger.handlers.clear()
    root_logger.propagate = False

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%SZ",
    )

    console_handler = logging.StreamHandler()
    console_handler.setLevel(level)
    console_handler.setFormatter(formatter)
    root_logger.addHandler(console_handler)

    if log_file is not None:
        log_path = Path(log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_path, mode="a", encoding="utf-8")
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(formatter)
        root_logger.addHandler(file_handler)

    return root_logger


def write_audit_record(
    logger: logging.Logger,
    source_path: str | Path,
    target_path: str | Path,
    source_hash: str | None,
    target_hash: str | None,
    config_path: str | Path,
    config: ReconConfig,
    result: ReconciliationResult,
    controls: list[ControlResult],
    overall_status: ControlStatus,
    elapsed_seconds: float,
    run_id: str | None = None,
    config_hash: str | None = None,
    output_files: list[Path] | None = None,
    stage_timings: dict[str, float] | None = None,
    peak_memory_mb: float | None = None,
) -> dict[str, Any]:
    """Emit a structured audit log entry capturing provenance, hashes, timings, and controls."""
    resolved_run_id = run_id or str(uuid.uuid4())
    resolved_cfg_hash = config_hash
    if resolved_cfg_hash is None and Path(config_path).is_file():
        resolved_cfg_hash = compute_file_sha256(config_path)

    output_hashes: dict[str, str] = {}
    for out_path in output_files or []:
        p = Path(out_path)
        if p.exists() and p.is_file():
            output_hashes[p.name] = compute_file_sha256(p)

    vb = result.variance_bridge
    src = result.source_summary
    tgt = result.target_summary

    payload: dict[str, Any] = {
        "run_id": resolved_run_id,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "overall_status": overall_status.value,
        "versions": {
            "recon_checker": __version__,
            "python": platform.python_version(),
            "pandas": pd.__version__,
        },
        "elapsed_seconds": round(elapsed_seconds, 4),
        "stage_timings_seconds": {
            k: round(v, 4) for k, v in (stage_timings or {}).items()
        },
        "peak_memory_mb": peak_memory_mb if peak_memory_mb is not None else get_peak_memory_mb(),
        "inputs": {
            "source_file": str(Path(source_path).resolve()),
            "source_sha256": source_hash,
            "target_file": str(Path(target_path).resolve()),
            "target_sha256": target_hash,
        },
        "config": {
            "config_file": str(Path(config_path).resolve()),
            "config_sha256": resolved_cfg_hash,
            "keys": config.keys,
            "amount_column": {
                "source": config.amount_column.source,
                "target": config.amount_column.target,
            },
            "date_column": {
                "source": config.date_column.source,
                "target": config.date_column.target,
            },
            "tolerance": config.tolerance,
            "case_mode": config.case_mode,
            "decimal_separator": config.decimal_separator,
            "thousands_separator": config.thousands_separator,
            "max_unmatched_pct": config.max_unmatched_pct,
            "max_mismatch_pct": config.max_mismatch_pct,
        },
        "output_hashes": output_hashes,
        "row_counts": {
            "source_raw": src.raw_row_count,
            "target_raw": tgt.raw_row_count,
            "source_unique_keys": src.unique_key_count,
            "target_unique_keys": tgt.unique_key_count,
            "matched_total": len(result.matched),
            "amount_mismatches_total": len(result.amount_mismatches),
            "true_mismatches": result.true_mismatch_count,
            "duplicate_affected_mismatches": result.duplicate_affected_mismatch_count,
            "unparseable_matched": result.unparseable_amount_match_count,
            "missing_in_target": len(result.missing_in_target),
            "missing_in_source": len(result.missing_in_source),
            "duplicate_rows": len(result.duplicates),
            "data_quality_rows": len(result.data_quality),
        },
        "totals": {
            "source_total_amount": round(src.total_amount, 4),
            "target_total_amount": round(tgt.total_amount, 4),
            "unexplained_residual": round(vb.unexplained_residual, 4),
        },
        "controls": [
            {
                "id": c.control_id,
                "name": c.name,
                "status": c.status.value,
                "critical": c.critical,
                "details": c.details,
            }
            for c in controls
        ],
    }

    logger.info("AUDIT_RECORD %s", json.dumps(payload, default=str))
    return payload
