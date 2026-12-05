# Reconciliation Checker

A production-quality Python CLI and library for reconciling two financial or operational datasets (such as an internal ledger vs. a bank statement), detecting exceptions using vectorized `pandas` operations, running 8 automated audit controls (`C1`–`C8`), and producing formatted Excel workbooks, CSV exception exports, variance bridges, and a reproducible SHA-256 audit log.

## Features

- **Input formats**: `.csv` (with chunked streaming for files $\ge 20\text{ MB}$) and `.xlsx` (`openpyxl`).
- **Configurable schema & composite keys**: YAML config supports composite matching keys (e.g. `transaction_id` + `date`), differing column names via `column_mappings`, optional date parsing, configurable separators (`decimal_separator`, `thousands_separator`), and amount tolerance.
- **Vectorized normalization & matching**:
  - Whitespace trimming, float-like key normalization (`1001.0` $\rightarrow$ `1001`), and case standardization (`upper`, `lower`, `preserve`)
  - Currency symbol stripping (`$`, `€`, `£`, `¥`, `₹`), configurable thousands/decimal separators, accounting negatives (`(123.45)` $\rightarrow$ `-123.45`), trailing minus (`123.45-` $\rightarrow$ `-123.45`), and `CR`/`DR` markers (`123.45 DR` $\rightarrow$ `-123.45`, `123.45 CR` $\rightarrow$ `+123.45`)
  - Consistent date parsing (`YYYY-MM-DD`)
  - Duplicate detection per dataset with file `row_number` and `occurrence_count`, plus pre-merge aggregation (`source_dup_count`, `target_dup_count`) to prevent many-to-many join explosions
  - Outer merge (`indicator=True`) classifying `MISSING_IN_TARGET`, `MISSING_IN_SOURCE`, `MATCHED`, `AMOUNT_MISMATCH` (`TRUE_MISMATCH` vs. `DUPLICATE_AFFECTED`), and `AMOUNT_UNPARSEABLE`
- **Automated Audit Controls (`C1`–`C8`)**: See [docs/controls_matrix.md](docs/controls_matrix.md) for the full matrix.
  - `C1` *(advisory by default)*: Record count comparison
  - `C2` *(critical)*: Control total comparison within tolerance
  - `C3` *(critical)*: Null/blank key check
  - `C4` *(critical)*: Invalid/non-numeric amount check
  - `C5` *(advisory by default)*: Duplicate key check
  - `C6` *(critical)*: Unmatched record check (with optional `max_unmatched_pct` WARNING band)
  - `C7` *(critical)*: Amount mismatch check — counts **`TRUE_MISMATCH` only** (with optional `max_mismatch_pct` WARNING band)
  - `C8` *(critical)*: File integrity — SHA-256 hashes, non-empty check, distinct-file check, and optional `--expected-source-sha256`
- **Audit-grade outputs**:
  - Formatted streaming Excel workbook (`Summary`, `Controls`, `Missing_in_Target`, `Missing_in_Source`, `Duplicates`, `Amount_Mismatches`, `Data_Quality`, and optional `Matched`) with frozen headers, auto-fitted column widths, red/amber/green status fills, spreadsheet formula-injection sanitization (`=`, `+`, `-`, `@`), and automatic CSV-only fallback if any exception sheet exceeds 100,000 rows
  - Variance bridge decomposing `Source Total - Target Total` with `Unexplained Residual = 0.00`, plus Source & Target Count Proofs
  - Per-category CSV exports and structured JSON audit log (`recon_audit.log`) with `run_id`, versions, input/config/output SHA-256 hashes, stage timings, and peak memory
  - Pipeline exit codes: `0` (pass / non-critical warnings only), `1` (critical control failure), `2` (config/input/data error)

## Installation

```bash
cd recon_checker
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux/macOS:
# source .venv/bin/activate

pip install -e ".[dev]"
# or: pip install -r requirements.txt
```

## Usage

### Run Web Dashboard UI

**Live GitHub Pages Demo (Static Browser Mode)**: https://kovid1805.github.io/Reconciliation-/

Launch the local FastAPI web workbench:

```bash
python -m recon_checker.web --host 127.0.0.1 --port 8000
# or via installed console script:
recon-checker-ui
```

Then open `http://127.0.0.1:8000` in your browser to upload files (or run the 10k sample dataset in one click), inspect the Variance Bridge, Count Proof, `C1`–`C8` Controls Matrix, and exception tables, and download `.xlsx`, `.csv`, and `.log` artifacts.

### Run Reconciliation (CLI)

```bash
python -m recon_checker \
  --source data/sample/ledger_sample.csv \
  --target data/sample/bank_sample.csv \
  --config config.example.yaml \
  --output reports/
```

Or via the installed console script:

```bash
recon-checker --source data/sample/ledger_sample.csv --target data/sample/bank_sample.csv --config config.example.yaml --output reports/
```

### CLI Options

| Flag | Description | Default |
|---|---|---|
| `--source` | Path to source dataset (`.csv` or `.xlsx`) | Required |
| `--target` | Path to target dataset (`.csv` or `.xlsx`) | Required |
| `--config` | Path to YAML configuration file | Required |
| `--output` | Output directory for reports & audit log | `reports/` |
| `--tolerance` | Override configured amount tolerance | From YAML (`0.01`) |
| `--expected-source-sha256` | Optional expected SHA-256 hex digest for source file (`C8`) | `None` |
| `--no-matched-sheet` | Omit `Matched` sheet/CSV (recommended for 1M+ rows) | `False` |
| `--log-level` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) | `INFO` |
| `--format` | Output format (`xlsx`, `csv`, `both`) | `both` |

### Exit Codes

| Code | Meaning |
|---|---|
| `0` | All critical controls passed (`PASS`, or `WARNING` on advisory/threshold-band checks) |
| `1` | One or more critical controls returned `FAIL` |
| `2` | Configuration, file I/O, missing column, or CLI/data validation error |

### Generate Sample Data & Run Tests

```bash
# Generate ~10,000-row sample datasets + injected_issues.json manifest
python generate_sample_data.py

# Generate 1,000,000-row benchmark datasets
python generate_sample_data.py --benchmark

# Run pytest suite
pytest -v
```

## Configuration Reference (`config.example.yaml`)

```yaml
keys:
  - transaction_id
  - date

amount_column:
  source: ledger_amount
  target: statement_amount

date_column:
  source: txn_date
  target: posting_date

tolerance: 0.01
case_mode: upper        # upper | lower | preserve
decimal_separator: "."
thousands_separator: ","
chunk_size: 250000      # CSV chunk size when file >= 20 MB

# Optional WARNING bands (% of total keys / matched keys)
# max_unmatched_pct: 1.0
# max_mismatch_pct: 1.0

column_mappings:
  source:
    txn_id: transaction_id
    txn_date: date
  target:
    bank_ref: transaction_id
    posting_date: date

critical_controls:
  - C2
  - C3
  - C4
  - C6
  - C7
  - C8
```

## 1M-Row Benchmark Results

Measured on 1,000,000 base rows per side (`ledger_1m.csv`: 999,968 rows, 35.82 MB; `bank_1m.csv`: 999,967 rows, 35.82 MB; `--format both`):

| Mode | Load (s) | Normalize (s) | Reconcile (s) | Controls (s) | Report (s) | Total (s) | Peak Memory (MB) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `--no-matched-sheet` | 2.01 | 10.40 | 3.89 | 0.001 | 0.38 | **16.68** | 1,296.34 |
| With `Matched` sheet | 1.63 | 10.85 | 3.27 | 0.001 | 107.97 | **123.73** | 1,493.72 |

Core reconciliation (`load` + `normalize` + `reconcile` + `controls`) finishes in **~16 seconds**; the difference with `Matched` enabled comes from serializing ~1,000,000 matched rows to `.xlsx` XML.

## Design Decisions & Limitations

1. **Duplicate Handling & `C7` (`TRUE_MISMATCH` vs. `DUPLICATE_AFFECTED`)**:
   - Duplicate keys are reported with every physical copy and `row_number` in `Duplicates`.
   - Before the outer merge, duplicate keys are aggregated by summing their amounts (`source_dup_count`, `target_dup_count`) so joins remain 1-to-1 and never explode into $N \times M$ rows.
   - Matched rows exceeding tolerance are tagged `root_cause = DUPLICATE_AFFECTED` if `source_dup_count > 1` or `target_dup_count > 1`, and `TRUE_MISMATCH` otherwise. Control `C7` counts **only `TRUE_MISMATCH`** so duplicate postings (already flagged by `C5`) are not double-counted as price/amount errors.
2. **Unparseable Amounts (`AMOUNT_UNPARSEABLE`)**:
   - In IEEE-754 floating point, `NaN > tolerance` evaluates to `False`. Matched keys where either side failed numeric parsing (including duplicate groups where any copy failed) are explicitly tagged `AMOUNT_UNPARSEABLE`, never `MATCHED`, and every offending raw row is exported to `Data_Quality` (`data_quality.csv`).
3. **Exact Variance Bridge & Count Proof**:
   - Both `Summary` and console output decompose `Source Total - Target Total` into `Missing in Target`, `Missing in Source`, `Net True Mismatches`, `Duplicate Effect`, `Within-Tolerance Diffs`, and `Invalid-Amount / Null-Key Rows` so `Unexplained Residual == 0.00`.
4. **Spreadsheet Safety & Large-Sheet Guardrails**:
   - String cells starting with `=`, `+`, `-`, `@`, `\t`, or `\r` are prefixed with `'` in Excel/CSV exports to prevent formula injection, without altering numeric columns.
   - If any exception sheet exceeds 100,000 rows, rows are written to CSV only and a notice is added to `Summary` and the sheet tab.
5. **Known Limitations**:
   - Both datasets are materialized in memory after chunked CSV loading; peak memory for 2M total rows is ~1.3–1.5 GB. Very large datasets (>10M rows) would require external/out-of-core sorting or DuckDB/Polars.
   - `CR`/`DR` parsing assumes standard accounting convention (`DR` $\rightarrow$ negative, `CR` $\rightarrow$ positive).
   - Excel `.xlsx` input uses `openpyxl` via `pandas.read_excel`, which is suited for moderate workbooks rather than 1M-row `.xlsx` inputs.
#   P r o j e c t - 2  
 