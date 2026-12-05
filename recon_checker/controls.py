"""Automated audit controls (C1-C8) returning PASS / FAIL / WARNING results."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from .config import DEFAULT_CRITICAL_CONTROLS
from .engine import ReconciliationResult
from .loader import DataLoadError, compute_file_sha256


class ControlStatus(str, Enum):
    """Standard control outcome statuses."""

    PASS = "PASS"
    WARNING = "WARNING"
    FAIL = "FAIL"


@dataclass(frozen=True)
class ControlResult:
    """Outcome of a single automated audit control."""

    control_id: str
    name: str
    status: ControlStatus
    critical: bool
    details: str
    metrics: dict[str, Any] = field(default_factory=dict)


def check_record_count(
    source_count: int,
    target_count: int,
    critical: bool = False,
) -> ControlResult:
    """C1: Compare raw record counts between source and target datasets (non-critical by default)."""
    diff = source_count - target_count
    if source_count == 0 and target_count == 0:
        return ControlResult(
            control_id="C1",
            name="Record Count Comparison",
            status=ControlStatus.WARNING,
            critical=critical,
            details="Both source and target datasets are empty (0 rows).",
            metrics={"source_count": 0, "target_count": 0, "difference": 0},
        )
    if diff == 0:
        return ControlResult(
            control_id="C1",
            name="Record Count Comparison",
            status=ControlStatus.PASS,
            critical=critical,
            details=f"Record counts match: source={source_count:,}, target={target_count:,}.",
            metrics={"source_count": source_count, "target_count": target_count, "difference": 0},
        )
    return ControlResult(
        control_id="C1",
        name="Record Count Comparison",
        status=ControlStatus.FAIL,
        critical=critical,
        details=(
            f"Record count mismatch: source={source_count:,}, target={target_count:,} "
            f"(diff={diff:+,})."
        ),
        metrics={"source_count": source_count, "target_count": target_count, "difference": diff},
    )


def check_control_total(
    source_total: float,
    target_total: float,
    tolerance: float = 0.01,
    critical: bool = True,
) -> ControlResult:
    """C2: Compare sum of valid amounts between source and target within tolerance."""
    diff = source_total - target_total
    abs_diff = abs(diff)
    within_tol = round(abs_diff, 10) <= round(tolerance, 10)
    status = ControlStatus.PASS if within_tol else ControlStatus.FAIL
    relation = "within" if within_tol else "exceeds"
    return ControlResult(
        control_id="C2",
        name="Control Total Comparison",
        status=status,
        critical=critical,
        details=(
            f"Source total={source_total:,.2f}, Target total={target_total:,.2f}, "
            f"abs_diff={abs_diff:,.4f} ({relation} tolerance={tolerance:.4f})."
        ),
        metrics={
            "source_total": source_total,
            "target_total": target_total,
            "difference": diff,
            "abs_difference": abs_diff,
            "tolerance": tolerance,
        },
    )


def check_null_keys(
    source_null_count: int,
    target_null_count: int,
    critical: bool = True,
) -> ControlResult:
    """C3: Verify neither dataset contains null or blank key values."""
    total_null = source_null_count + target_null_count
    status = ControlStatus.PASS if total_null == 0 else ControlStatus.FAIL
    return ControlResult(
        control_id="C3",
        name="Null/Blank Key Check",
        status=status,
        critical=critical,
        details=(
            "No null or blank keys detected."
            if total_null == 0
            else f"Detected {total_null:,} rows with null/blank keys "
            f"(source={source_null_count:,}, target={target_null_count:,})."
        ),
        metrics={
            "source_null_keys": source_null_count,
            "target_null_keys": target_null_count,
            "total_null_keys": total_null,
        },
    )


def check_invalid_amounts(
    source_invalid_count: int,
    target_invalid_count: int,
    critical: bool = True,
) -> ControlResult:
    """C4: Verify all amount values parse cleanly as finite numbers."""
    total_invalid = source_invalid_count + target_invalid_count
    status = ControlStatus.PASS if total_invalid == 0 else ControlStatus.FAIL
    return ControlResult(
        control_id="C4",
        name="Invalid/Non-Numeric Amount Check",
        status=status,
        critical=critical,
        details=(
            "All amount values parsed cleanly."
            if total_invalid == 0
            else f"Detected {total_invalid:,} rows with invalid/non-numeric amounts "
            f"(source={source_invalid_count:,}, target={target_invalid_count:,})."
        ),
        metrics={
            "source_invalid_amounts": source_invalid_count,
            "target_invalid_amounts": target_invalid_count,
            "total_invalid_amounts": total_invalid,
        },
    )


def check_duplicate_keys(
    source_dup_rows: int,
    target_dup_rows: int,
    source_dup_keys: int = 0,
    target_dup_keys: int = 0,
    critical: bool = False,
) -> ControlResult:
    """C5: Verify neither dataset contains duplicate matching keys (non-critical by default)."""
    total_dup_rows = source_dup_rows + target_dup_rows
    status = ControlStatus.PASS if total_dup_rows == 0 else ControlStatus.FAIL
    return ControlResult(
        control_id="C5",
        name="Duplicate Key Check",
        status=status,
        critical=critical,
        details=(
            "No duplicate keys detected."
            if total_dup_rows == 0
            else (
                f"Detected {total_dup_rows:,} duplicate rows across "
                f"{source_dup_keys + target_dup_keys:,} keys "
                f"(source_rows={source_dup_rows:,}, target_rows={target_dup_rows:,})."
            )
        ),
        metrics={
            "source_duplicate_rows": source_dup_rows,
            "target_duplicate_rows": target_dup_rows,
            "source_duplicate_keys": source_dup_keys,
            "target_duplicate_keys": target_dup_keys,
            "total_duplicate_rows": total_dup_rows,
        },
    )


def check_unmatched_records(
    missing_in_target_count: int,
    missing_in_source_count: int,
    total_unique_keys: int | None = None,
    max_unmatched_pct: float | None = None,
    critical: bool = True,
) -> ControlResult:
    """C6: Verify unmatched records, supporting optional WARNING threshold percentage."""
    total_unmatched = missing_in_target_count + missing_in_source_count
    denom = total_unique_keys if total_unique_keys and total_unique_keys > 0 else max(1, total_unmatched)
    unmatched_pct = (total_unmatched / denom) * 100.0 if total_unmatched > 0 else 0.0

    if total_unmatched == 0:
        status = ControlStatus.PASS
        details = "All valid keys matched between source and target."
    elif max_unmatched_pct is not None and unmatched_pct <= max_unmatched_pct:
        status = ControlStatus.WARNING
        details = (
            f"Detected {total_unmatched:,} unmatched keys ({unmatched_pct:.4f}% <= "
            f"warning band {max_unmatched_pct:.4f}%): "
            f"missing_in_target={missing_in_target_count:,}, "
            f"missing_in_source={missing_in_source_count:,}."
        )
    else:
        status = ControlStatus.FAIL
        band_note = (
            f" ({unmatched_pct:.4f}% > max_unmatched_pct={max_unmatched_pct:.4f}%)"
            if max_unmatched_pct is not None
            else ""
        )
        details = (
            f"Detected {total_unmatched:,} unmatched keys{band_note} "
            f"(missing_in_target={missing_in_target_count:,}, "
            f"missing_in_source={missing_in_source_count:,})."
        )

    return ControlResult(
        control_id="C6",
        name="Unmatched Record Check",
        status=status,
        critical=critical,
        details=details,
        metrics={
            "missing_in_target": missing_in_target_count,
            "missing_in_source": missing_in_source_count,
            "total_unmatched": total_unmatched,
            "unmatched_pct": round(unmatched_pct, 6),
            "max_unmatched_pct": max_unmatched_pct,
        },
    )


def check_amount_mismatches(
    true_mismatch_count: int,
    tolerance: float = 0.01,
    duplicate_affected_count: int = 0,
    matched_count: int | None = None,
    max_mismatch_pct: float | None = None,
    critical: bool = True,
) -> ControlResult:
    """C7: Verify matched keys have no TRUE_MISMATCH rows beyond tolerance.

    Duplicate-affected mismatches are reported in metrics/details but excluded from the C7
    failure count because duplicate aggregation is already captured under C5.
    """
    denom = matched_count if matched_count and matched_count > 0 else max(1, true_mismatch_count)
    mismatch_pct = (true_mismatch_count / denom) * 100.0 if true_mismatch_count > 0 else 0.0
    dup_note = (
        f" (excluding {duplicate_affected_count:,} DUPLICATE_AFFECTED)"
        if duplicate_affected_count > 0
        else ""
    )

    if true_mismatch_count == 0:
        status = ControlStatus.PASS
        details = f"All non-duplicate matched keys are within tolerance ({tolerance:.4f}){dup_note}."
    elif max_mismatch_pct is not None and mismatch_pct <= max_mismatch_pct:
        status = ControlStatus.WARNING
        details = (
            f"Detected {true_mismatch_count:,} TRUE_MISMATCH keys ({mismatch_pct:.4f}% <= "
            f"warning band {max_mismatch_pct:.4f}%) exceeding tolerance ({tolerance:.4f}){dup_note}."
        )
    else:
        status = ControlStatus.FAIL
        band_note = (
            f" ({mismatch_pct:.4f}% > max_mismatch_pct={max_mismatch_pct:.4f}%)"
            if max_mismatch_pct is not None
            else ""
        )
        details = (
            f"Detected {true_mismatch_count:,} TRUE_MISMATCH keys{band_note} "
            f"exceeding tolerance ({tolerance:.4f}){dup_note}."
        )

    return ControlResult(
        control_id="C7",
        name="Amount Mismatch Check",
        status=status,
        critical=critical,
        details=details,
        metrics={
            "true_amount_mismatches": true_mismatch_count,
            "duplicate_affected_mismatches": duplicate_affected_count,
            "mismatch_pct": round(mismatch_pct, 6),
            "max_mismatch_pct": max_mismatch_pct,
            "tolerance": tolerance,
        },
    )


def check_file_integrity(
    source_path: str | Path | None = None,
    target_path: str | Path | None = None,
    source_hash: str | None = None,
    target_hash: str | None = None,
    expected_source_sha256: str | None = None,
    source_row_count: int | None = None,
    target_row_count: int | None = None,
    critical: bool = True,
) -> ControlResult:
    """C8: Verify SHA-256 hashes, non-empty inputs, distinct source/target files, and expected hash."""
    if not source_path and not target_path and not (source_hash and target_hash):
        return ControlResult(
            control_id="C8",
            name="File Integrity (SHA-256)",
            status=ControlStatus.WARNING,
            critical=critical,
            details="File paths not provided; SHA-256 integrity hash skipped (in-memory run).",
            metrics={"source_sha256": source_hash, "target_sha256": target_hash},
        )

    src_p = Path(source_path) if source_path else None
    tgt_p = Path(target_path) if target_path else None

    try:
        src_digest = source_hash or (compute_file_sha256(src_p) if src_p else None)
        tgt_digest = target_hash or (compute_file_sha256(tgt_p) if tgt_p else None)
    except DataLoadError as exc:
        return ControlResult(
            control_id="C8",
            name="File Integrity (SHA-256)",
            status=ControlStatus.FAIL,
            critical=critical,
            details=f"File integrity check failed: {exc}",
            metrics={"source_sha256": None, "target_sha256": None},
        )

    empty_reasons: list[str] = []
    if src_p and src_p.exists() and src_p.stat().st_size == 0:
        empty_reasons.append(f"source file '{src_p.name}' is 0 bytes")
    if tgt_p and tgt_p.exists() and tgt_p.stat().st_size == 0:
        empty_reasons.append(f"target file '{tgt_p.name}' is 0 bytes")
    if source_row_count is not None and source_row_count == 0:
        empty_reasons.append("source dataset has 0 rows")
    if target_row_count is not None and target_row_count == 0:
        empty_reasons.append("target dataset has 0 rows")

    if empty_reasons:
        return ControlResult(
            control_id="C8",
            name="File Integrity (SHA-256)",
            status=ControlStatus.FAIL,
            critical=critical,
            details=f"Empty input detected: {'; '.join(empty_reasons)}.",
            metrics={"source_sha256": src_digest, "target_sha256": tgt_digest},
        )

    if src_digest and tgt_digest and src_digest == tgt_digest:
        return ControlResult(
            control_id="C8",
            name="File Integrity (SHA-256)",
            status=ControlStatus.FAIL,
            critical=critical,
            details=(
                f"Source and target files have identical SHA-256 hashes ({src_digest[:16]}...); "
                "refusing self-comparison."
            ),
            metrics={"source_sha256": src_digest, "target_sha256": tgt_digest},
        )

    if expected_source_sha256:
        expected_clean = expected_source_sha256.strip().lower()
        if not src_digest or src_digest.lower() != expected_clean:
            return ControlResult(
                control_id="C8",
                name="File Integrity (SHA-256)",
                status=ControlStatus.FAIL,
                critical=critical,
                details=(
                    f"Source SHA-256 mismatch: expected={expected_clean[:16]}..., "
                    f"actual={(src_digest or 'N/A')[:16]}..."
                ),
                metrics={
                    "source_sha256": src_digest,
                    "target_sha256": tgt_digest,
                    "expected_source_sha256": expected_clean,
                },
            )

    return ControlResult(
        control_id="C8",
        name="File Integrity (SHA-256)",
        status=ControlStatus.PASS,
        critical=critical,
        details=f"source_sha256={(src_digest or '')[:16]}..., target_sha256={(tgt_digest or '')[:16]}...",
        metrics={
            "source_sha256": src_digest,
            "target_sha256": tgt_digest,
            "expected_source_sha256": expected_source_sha256,
        },
    )


def evaluate_overall_status(results: list[ControlResult]) -> ControlStatus:
    """Return FAIL if any critical control fails; WARNING on non-critical fail/warning; else PASS."""
    if any(r.critical and r.status == ControlStatus.FAIL for r in results):
        return ControlStatus.FAIL
    if any(r.status in {ControlStatus.FAIL, ControlStatus.WARNING} for r in results):
        return ControlStatus.WARNING
    return ControlStatus.PASS


def run_all_controls(
    result: ReconciliationResult,
    source_path: str | Path | None = None,
    target_path: str | Path | None = None,
    source_hash: str | None = None,
    target_hash: str | None = None,
    expected_source_sha256: str | None = None,
    critical_controls: frozenset[str] | None = None,
    max_unmatched_pct: float | None = None,
    max_mismatch_pct: float | None = None,
) -> tuple[list[ControlResult], ControlStatus]:
    """Execute controls C1-C8 against reconciliation results and compute overall status."""
    critical = (
        critical_controls
        if critical_controls is not None
        else frozenset(DEFAULT_CRITICAL_CONTROLS)
    )
    src = result.source_summary
    tgt = result.target_summary

    total_unique_keys = len(result.matched) + len(result.missing_in_target) + len(result.missing_in_source)
    matched_valid_amount_count = len(result.matched) - result.unparseable_amount_match_count

    controls = [
        check_record_count(
            src.raw_row_count, tgt.raw_row_count, critical="C1" in critical
        ),
        check_control_total(
            src.total_amount,
            tgt.total_amount,
            tolerance=result.tolerance,
            critical="C2" in critical,
        ),
        check_null_keys(
            src.null_key_count, tgt.null_key_count, critical="C3" in critical
        ),
        check_invalid_amounts(
            src.invalid_amount_count, tgt.invalid_amount_count, critical="C4" in critical
        ),
        check_duplicate_keys(
            src.duplicate_row_count,
            tgt.duplicate_row_count,
            source_dup_keys=src.duplicate_key_count,
            target_dup_keys=tgt.duplicate_key_count,
            critical="C5" in critical,
        ),
        check_unmatched_records(
            len(result.missing_in_target),
            len(result.missing_in_source),
            total_unique_keys=total_unique_keys,
            max_unmatched_pct=max_unmatched_pct,
            critical="C6" in critical,
        ),
        check_amount_mismatches(
            result.true_mismatch_count,
            tolerance=result.tolerance,
            duplicate_affected_count=result.duplicate_affected_mismatch_count,
            matched_count=matched_valid_amount_count,
            max_mismatch_pct=max_mismatch_pct,
            critical="C7" in critical,
        ),
        check_file_integrity(
            source_path=source_path,
            target_path=target_path,
            source_hash=source_hash,
            target_hash=target_hash,
            expected_source_sha256=expected_source_sha256,
            source_row_count=src.raw_row_count,
            target_row_count=tgt.raw_row_count,
            critical="C8" in critical,
        ),
    ]
    overall = evaluate_overall_status(controls)
    return controls, overall
