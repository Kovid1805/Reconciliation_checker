"""Excel, CSV, and console reporting for Reconciliation Checker."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
import pandas as pd

from .controls import ControlResult, ControlStatus
from .engine import ReconciliationResult

HEADER_FILL = PatternFill(start_color="1F3864", end_color="1F3864", fill_type="solid")
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
SUBHEADER_FILL = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")
SUBHEADER_FONT = Font(name="Calibri", size=11, bold=True, color="1F3864")

PASS_FILL = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
PASS_FONT = Font(name="Calibri", size=11, bold=True, color="006100")

WARNING_FILL = PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid")
WARNING_FONT = Font(name="Calibri", size=11, bold=True, color="9C6500")

FAIL_FILL = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
FAIL_FONT = Font(name="Calibri", size=11, bold=True, color="9C0006")

THIN_BORDER = Border(
    left=Side(style="thin", color="D9D9D9"),
    right=Side(style="thin", color="D9D9D9"),
    top=Side(style="thin", color="D9D9D9"),
    bottom=Side(style="thin", color="D9D9D9"),
)

STATUS_STYLE_MAP: dict[str, tuple[PatternFill, Font]] = {
    "PASS": (PASS_FILL, PASS_FONT),
    "MATCHED": (PASS_FILL, PASS_FONT),
    "WITHIN_TOLERANCE": (PASS_FILL, PASS_FONT),
    "WARNING": (WARNING_FILL, WARNING_FONT),
    "DUPLICATE_AFFECTED": (WARNING_FILL, WARNING_FONT),
    "FAIL": (FAIL_FILL, FAIL_FONT),
    "MISSING_IN_TARGET": (FAIL_FILL, FAIL_FONT),
    "MISSING_IN_SOURCE": (FAIL_FILL, FAIL_FONT),
    "AMOUNT_MISMATCH": (FAIL_FILL, FAIL_FONT),
    "AMOUNT_UNPARSEABLE": (FAIL_FILL, FAIL_FONT),
    "TRUE_MISMATCH": (FAIL_FILL, FAIL_FONT),
    "UNPARSEABLE_AMOUNT": (FAIL_FILL, FAIL_FONT),
    "NULL_KEY": (FAIL_FILL, FAIL_FONT),
    "INVALID_AMOUNT": (FAIL_FILL, FAIL_FONT),
    "NULL_KEY; INVALID_AMOUNT": (FAIL_FILL, FAIL_FONT),
}

EXCEL_MAX_ROWS = 1_048_575
EXCEL_EXCEPTION_MAX_ROWS = 100_000
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_cell_value(value: Any) -> Any:
    """Neutralize spreadsheet formula-injection payloads on string values."""
    if isinstance(value, str) and value.startswith(FORMULA_PREFIXES):
        return f"'{value}"
    return value


def sanitize_dataframe_for_export(df: pd.DataFrame) -> pd.DataFrame:
    """Sanitize string/object columns against spreadsheet formula injection (=, +, -, @)."""
    if df.empty:
        return df
    out = df.copy()
    for col in out.columns:
        dtype = out[col].dtype
        if pd.api.types.is_string_dtype(dtype) or dtype == object:
            series = out[col]
            mask = series.notna() & series.astype(str).str.startswith(FORMULA_PREFIXES)
            if bool(mask.any()):
                out[col] = series.where(~mask, "'" + series.astype(str))
    return out


def _apply_status_style(cell: Any, value: Any) -> None:
    """Apply red/amber/green fill & font to status-like cells."""
    key = str(value).strip().upper()
    style = STATUS_STYLE_MAP.get(key)
    if style:
        cell.fill, cell.font = style


def _compute_column_widths(df: pd.DataFrame, sample_rows: int = 500) -> dict[int, int]:
    """Estimate readable column widths from headers and a bounded sample of rows."""
    widths: dict[int, int] = {}
    for col_idx, col_name in enumerate(df.columns, start=1):
        widths[col_idx] = min(max(len(str(col_name)) + 4, 12), 55)

    if df.empty:
        return widths

    sample = df.iloc[:sample_rows]
    for col_idx, col_name in enumerate(df.columns, start=1):
        max_len = widths[col_idx]
        str_lens = sample[col_name].dropna().astype(str).str.len()
        if not str_lens.empty:
            observed = int(str_lens.max()) + 3
            if observed > max_len:
                max_len = min(observed, 55)
        widths[col_idx] = max_len
    return widths


def _make_header_row(ws: Any, headers: list[str]) -> list[WriteOnlyCell]:
    """Build styled WriteOnlyCell header cells."""
    cells: list[WriteOnlyCell] = []
    for text in headers:
        cell = WriteOnlyCell(ws, value=sanitize_cell_value(text))
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = THIN_BORDER
        cells.append(cell)
    return cells


def _write_dataframe_sheet(
    wb: openpyxl.Workbook,
    sheet_name: str,
    df: pd.DataFrame,
    status_columns: set[str] | None = None,
    max_rows: int | None = None,
    overflow_csv_path: Path | None = None,
) -> bool:
    """Write a DataFrame to a write-only worksheet.

    Returns True if the sheet overflowed ``max_rows`` and was redirected to CSV only.
    """
    ws = wb.create_sheet(title=sheet_name[:31])
    ws.freeze_panes = "A2"

    if max_rows is not None and len(df) > max_rows:
        ws.column_dimensions["A"].width = 80
        ws.append(_make_header_row(ws, ["Notice"]))
        csv_name = overflow_csv_path.name if overflow_csv_path else f"{sheet_name.lower()}.csv"
        ws.append(
            [
                f"Row count ({len(df):,}) exceeds {max_rows:,} Excel sheet limit; "
                f"exported to {csv_name} only."
            ]
        )
        return True

    columns = list(df.columns)
    if not columns:
        ws.column_dimensions["A"].width = 20
        ws.append(_make_header_row(ws, ["No data"]))
        return False

    widths = _compute_column_widths(df)
    for col_idx, width in widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    ws.append(_make_header_row(ws, [str(c) for c in columns]))

    export_df = sanitize_dataframe_for_export(df)
    if len(export_df) > EXCEL_MAX_ROWS:
        export_df = export_df.iloc[:EXCEL_MAX_ROWS]

    status_col_indices = {
        idx for idx, col in enumerate(columns) if status_columns and col in status_columns
    }
    use_cell_styling = bool(status_col_indices) and len(export_df) <= 50_000

    records = export_df.where(pd.notna(export_df), None).to_numpy().tolist()
    if use_cell_styling:
        for row_vals in records:
            styled_row: list[Any] = []
            for idx, val in enumerate(row_vals):
                if idx in status_col_indices and val is not None:
                    cell = WriteOnlyCell(ws, value=val)
                    _apply_status_style(cell, val)
                    styled_row.append(cell)
                else:
                    styled_row.append(val)
            ws.append(styled_row)
    else:
        for row_vals in records:
            ws.append(row_vals)

    return False


def _controls_to_dataframe(controls: list[ControlResult]) -> pd.DataFrame:
    """Convert ControlResult objects into a tabular DataFrame."""
    rows = [
        {
            "control_id": c.control_id,
            "control_name": c.name,
            "status": c.status.value,
            "critical": "YES" if c.critical else "NO",
            "details": c.details,
        }
        for c in controls
    ]
    return pd.DataFrame(rows)


def _build_summary_sheet(
    wb: openpyxl.Workbook,
    result: ReconciliationResult,
    overall_status: ControlStatus,
    source_label: str,
    target_label: str,
    source_hash: str | None,
    target_hash: str | None,
    overflow_notes: list[str] | None = None,
) -> None:
    """Populate the executive Summary worksheet with counts, variance bridge, and count proof."""
    ws = wb.create_sheet(title="Summary")
    ws.freeze_panes = "A2"
    ws.column_dimensions["A"].width = 44
    ws.column_dimensions["B"].width = 74

    title_cell = WriteOnlyCell(ws, value="Reconciliation Summary Report")
    title_cell.fill = HEADER_FILL
    title_cell.font = Font(name="Calibri", size=13, bold=True, color="FFFFFF")
    title_cell.alignment = Alignment(horizontal="left", vertical="center")
    spacer_cell = WriteOnlyCell(ws, value="")
    spacer_cell.fill = HEADER_FILL
    ws.append([title_cell, spacer_cell])

    src = result.source_summary
    tgt = result.target_summary
    vb = result.variance_bridge
    matched_ok = int((result.matched["match_status"] == "MATCHED").sum()) if not result.matched.empty else 0

    def _section_row(label: str) -> list[WriteOnlyCell]:
        c1 = WriteOnlyCell(ws, value=label)
        c2 = WriteOnlyCell(ws, value="Value")
        c1.fill = SUBHEADER_FILL
        c1.font = SUBHEADER_FONT
        c2.fill = SUBHEADER_FILL
        c2.font = SUBHEADER_FONT
        return [c1, c2]

    meta_rows: list[tuple[str, Any]] = [
        ("Run Timestamp (UTC)", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")),
        ("Overall Control Status", overall_status.value),
        ("Tolerance", result.tolerance),
        ("Source File", sanitize_cell_value(source_label)),
        ("Source SHA-256", source_hash or "N/A"),
        ("Target File", sanitize_cell_value(target_label)),
        ("Target SHA-256", target_hash or "N/A"),
    ]
    for label, val in meta_rows:
        if label == "Overall Control Status":
            c2 = WriteOnlyCell(ws, value=val)
            _apply_status_style(c2, val)
            ws.append([label, c2])
        else:
            ws.append([label, val])

    ws.append(["", ""])
    ws.append(_section_row("Reconciliation Counts"))
    count_rows: list[tuple[str, Any]] = [
        ("Source Raw Rows", src.raw_row_count),
        ("Target Raw Rows", tgt.raw_row_count),
        ("Matched Keys (Within Tolerance)", matched_ok),
        ("Amount Mismatches (Total)", len(result.amount_mismatches)),
        ("  - TRUE_MISMATCH", result.true_mismatch_count),
        ("  - DUPLICATE_AFFECTED", result.duplicate_affected_mismatch_count),
        ("Unparseable Matched Keys (AMOUNT_UNPARSEABLE)", result.unparseable_amount_match_count),
        ("Missing in Target", len(result.missing_in_target)),
        ("Missing in Source", len(result.missing_in_source)),
        ("Duplicate Rows Flagged", len(result.duplicates)),
        ("Data Quality Issues (Null Keys / Invalid Amt)", len(result.data_quality)),
    ]
    for label, val in count_rows:
        ws.append([label, val])

    ws.append(["", ""])
    ws.append(_section_row("Count Proof"))
    ws.append(
        [
            "Source Count Proof",
            f"{src.raw_row_count:,} raw -> -{src.null_key_count:,} null = "
            f"{src.valid_key_row_count:,} valid -> -{src.duplicate_excess_rows:,} dup excess = "
            f"{src.unique_key_count:,} unique == {len(result.matched):,} matched + "
            f"{len(result.missing_in_target):,} missing_in_target",
        ]
    )
    ws.append(
        [
            "Target Count Proof",
            f"{tgt.raw_row_count:,} raw -> -{tgt.null_key_count:,} null = "
            f"{tgt.valid_key_row_count:,} valid -> -{tgt.duplicate_excess_rows:,} dup excess = "
            f"{tgt.unique_key_count:,} unique == {len(result.matched):,} matched + "
            f"{len(result.missing_in_source):,} missing_in_source",
        ]
    )

    ws.append(["", ""])
    ws.append(_section_row("Variance Bridge (Source Total - Target Total)"))
    bridge_rows: list[tuple[str, Any]] = [
        ("Source Total Amount", round(src.total_amount, 4)),
        ("Target Total Amount", round(tgt.total_amount, 4)),
        ("Control Total Difference (Source - Target)", round(vb.control_total_diff, 4)),
        ("(+) Missing in Target Amount", round(vb.missing_in_target_amount, 4)),
        ("(-) Missing in Source Amount", round(-vb.missing_in_source_amount, 4)),
        ("(+/-) Net True Mismatch Differences", round(vb.net_true_mismatch_diff, 4)),
        ("(+/-) Duplicate-Affected Key Effect", round(vb.duplicate_effect, 4)),
        ("(+/-) Within-Tolerance Diffs", round(vb.within_tolerance_diff, 4)),
        ("(+/-) Invalid-Amount & Null-Key Rows", round(vb.invalid_and_null_row_effect, 4)),
        ("(=) Explained Variance Total", round(vb.explained_total, 4)),
        ("Unexplained Residual (must be 0.00)", round(vb.unexplained_residual, 4)),
    ]
    for label, val in bridge_rows:
        ws.append([label, val])

    if overflow_notes:
        ws.append(["", ""])
        ws.append(_section_row("Overflowed Exception Sheets (CSV Only)"))
        for note in overflow_notes:
            ws.append(["Overflow Notice", note])


def export_excel(
    output_path: str | Path,
    result: ReconciliationResult,
    controls: list[ControlResult],
    overall_status: ControlStatus,
    include_matched: bool = True,
    source_label: str = "source",
    target_label: str = "target",
    source_hash: str | None = None,
    target_hash: str | None = None,
    exception_row_limit: int = EXCEL_EXCEPTION_MAX_ROWS,
) -> Path:
    """Write formatted Excel reconciliation report workbook (streaming write-only mode)."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    exception_defs: list[tuple[str, str, pd.DataFrame, set[str] | None]] = [
        ("Missing_in_Target", "missing_in_target.csv", result.missing_in_target, {"status"}),
        ("Missing_in_Source", "missing_in_source.csv", result.missing_in_source, {"status"}),
        ("Duplicates", "duplicates.csv", result.duplicates, None),
        (
            "Amount_Mismatches",
            "amount_mismatches.csv",
            result.amount_mismatches,
            {"match_status", "root_cause"},
        ),
        ("Data_Quality", "data_quality.csv", result.data_quality, {"issue_type"}),
    ]

    overflow_notes: list[str] = []
    overflow_csv_paths: dict[str, Path] = {}
    for sheet_name, csv_name, df, _ in exception_defs:
        if len(df) > exception_row_limit:
            csv_path = path.parent / csv_name
            sanitize_dataframe_for_export(df).to_csv(csv_path, index=False)
            overflow_csv_paths[sheet_name] = csv_path
            overflow_notes.append(
                f"{sheet_name} ({len(df):,} rows > {exception_row_limit:,}) written to {csv_name} only."
            )

    wb = openpyxl.Workbook(write_only=True)
    _build_summary_sheet(
        wb,
        result=result,
        overall_status=overall_status,
        source_label=source_label,
        target_label=target_label,
        source_hash=source_hash,
        target_hash=target_hash,
        overflow_notes=overflow_notes,
    )

    controls_df = _controls_to_dataframe(controls)
    _write_dataframe_sheet(wb, "Controls", controls_df, status_columns={"status"})

    for sheet_name, _, df, status_cols in exception_defs:
        _write_dataframe_sheet(
            wb,
            sheet_name,
            df,
            status_columns=status_cols,
            max_rows=exception_row_limit,
            overflow_csv_path=overflow_csv_paths.get(sheet_name),
        )

    if include_matched:
        _write_dataframe_sheet(
            wb, "Matched", result.matched, status_columns={"match_status", "root_cause"}
        )

    wb.save(path)
    return path


def export_csvs(
    output_dir: str | Path,
    result: ReconciliationResult,
    controls: list[ControlResult],
    include_matched: bool = False,
) -> dict[str, Path]:
    """Export each exception category, Data_Quality, and controls to individual CSV files."""
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    exports: dict[str, pd.DataFrame] = {
        "controls": _controls_to_dataframe(controls),
        "missing_in_target": result.missing_in_target,
        "missing_in_source": result.missing_in_source,
        "duplicates": result.duplicates,
        "amount_mismatches": result.amount_mismatches,
        "data_quality": result.data_quality,
    }
    if include_matched:
        exports["matched"] = result.matched

    written: dict[str, Path] = {}
    for name, df in exports.items():
        csv_path = out_path / f"{name}.csv"
        sanitize_dataframe_for_export(df).to_csv(csv_path, index=False)
        written[name] = csv_path
    return written


def format_console_summary(
    result: ReconciliationResult,
    controls: list[ControlResult],
    overall_status: ControlStatus,
    elapsed_seconds: float | None = None,
) -> str:
    """Render an audit-ready console summary including count proof and variance bridge."""
    src = result.source_summary
    tgt = result.target_summary
    vb = result.variance_bridge
    matched_within_tol = (
        int((result.matched["match_status"] == "MATCHED").sum())
        if not result.matched.empty
        else 0
    )

    lines = [
        "=" * 78,
        "RECONCILIATION CHECKER - EXECUTION SUMMARY",
        "=" * 78,
        f"Overall Control Status : {overall_status.value}",
        f"Amount Tolerance       : {result.tolerance:.4f}",
    ]
    if elapsed_seconds is not None:
        lines.append(f"Elapsed Time           : {elapsed_seconds:.2f}s")

    lines.extend(
        [
            "-" * 78,
            "COUNT PROOF:",
            (
                f"  Source : {src.raw_row_count:,} raw -> -{src.null_key_count:,} null = "
                f"{src.valid_key_row_count:,} valid -> -{src.duplicate_excess_rows:,} dup excess = "
                f"{src.unique_key_count:,} unique == {len(result.matched):,} matched + "
                f"{len(result.missing_in_target):,} missing_in_target"
            ),
            (
                f"  Target : {tgt.raw_row_count:,} raw -> -{tgt.null_key_count:,} null = "
                f"{tgt.valid_key_row_count:,} valid -> -{tgt.duplicate_excess_rows:,} dup excess = "
                f"{tgt.unique_key_count:,} unique == {len(result.matched):,} matched + "
                f"{len(result.missing_in_source):,} missing_in_source"
            ),
            "-" * 78,
            f"Matched (Within Tol)   : {matched_within_tol:,}",
            (
                f"Amount Mismatches      : {len(result.amount_mismatches):,} "
                f"(TRUE_MISMATCH={result.true_mismatch_count:,}, "
                f"DUPLICATE_AFFECTED={result.duplicate_affected_mismatch_count:,})"
            ),
            f"Unparseable Matched    : {result.unparseable_amount_match_count:,}",
            f"Missing in Target      : {len(result.missing_in_target):,}",
            f"Missing in Source      : {len(result.missing_in_source):,}",
            f"Duplicate Rows         : {len(result.duplicates):,}",
            f"Data Quality Rows      : {len(result.data_quality):,} "
            f"(null_keys={src.null_key_count + tgt.null_key_count:,}, "
            f"invalid_amounts={src.invalid_amount_count + tgt.invalid_amount_count:,})",
            "-" * 78,
            "VARIANCE BRIDGE (Source Total - Target Total):",
            f"  Source Total Amount        : {src.total_amount:>18,.2f}",
            f"  Target Total Amount        : {tgt.total_amount:>18,.2f}",
            f"  Control Total Difference   : {vb.control_total_diff:>+18,.4f}",
            f"  (+) Missing in Target      : {vb.missing_in_target_amount:>+18,.4f}",
            f"  (-) Missing in Source      : {-vb.missing_in_source_amount:>+18,.4f}",
            f"  (+/-) Net True Mismatches  : {vb.net_true_mismatch_diff:>+18,.4f}",
            f"  (+/-) Duplicate Effect     : {vb.duplicate_effect:>+18,.4f}",
            f"  (+/-) Within-Tol Diffs     : {vb.within_tolerance_diff:>+18,.4f}",
            f"  (+/-) Invalid/Null Rows    : {vb.invalid_and_null_row_effect:>+18,.4f}",
            f"  (=) Explained Variance     : {vb.explained_total:>+18,.4f}",
            f"  Unexplained Residual       : {vb.unexplained_residual:>+18,.4f}",
            "-" * 78,
            "CONTROLS REPORT:",
        ]
    )
    for c in controls:
        crit_tag = "CRITICAL" if c.critical else "ADVISORY"
        lines.append(f"  [{c.status.value:<7}] {c.control_id} ({crit_tag}) - {c.name}: {c.details}")
    lines.append("=" * 78)
    return "\n".join(lines)
