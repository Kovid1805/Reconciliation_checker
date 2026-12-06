# Reconciliation Checker

[![Live Dashboard](https://img.shields.io/badge/Live%20Demo-GitHub%20Pages-1d4ed8)](https://kovid1805.github.io/Recon_checker/)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776ab)](https://www.python.org/)
[![CI](https://github.com/Kovid1805/Recon_checker/actions/workflows/pages.yml/badge.svg)](https://github.com/Kovid1805/Recon_checker/actions)

Automated financial dataset reconciliation for Python and the browser. Compare two files (like an internal ledger and a bank statement), surface missing, duplicate, and mismatched records using vectorized `pandas`, run 8 audit controls (`C1`–`C8`), and export an audit-ready Excel workbook, CSVs, and a SHA-256 log.

---

## Live Demo & Quick Start

- **Try it in your browser (no install needed):** https://kovid1805.github.io/Recon_checker/
  Runs directly in-browser with one-click clean and fault-injected sample datasets, interactive charts, Variance Bridge, and CSV/audit log exports.

### Run Locally

```bash
git clone https://github.com/Kovid1805/Recon_checker.git
cd Recon_checker

python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS / Linux:      source .venv/bin/activate

pip install -e ".[dev]"
```

Launch the local web workbench:

```bash
python -m recon_checker.web --host 127.0.0.1 --port 8000
# Open http://127.0.0.1:8000
```

Or run from the command line:

```bash
python generate_sample_data.py --clean

python -m recon_checker \
  --source data/sample/ledger_sample.csv \
  --target data/sample/bank_sample.csv \
  --config config.example.yaml \
  --output reports/sample
```

---

## What It Produces

- **Web Workbench (`recon_checker.web`)**: Drag-and-drop uploads, Config Builder / YAML editor, Outcome Donut, Control Health Scorecard, Mismatch Buckets, Daily Volume Trend, Top Variance Drivers, and a paginated Exception Explorer.
- **Excel Report (`reconciliation_report.xlsx`)**: Styled sheets for `Summary`, `Controls`, `Missing_in_Target`, `Missing_in_Source`, `Duplicates`, `Amount_Mismatches`, `Data_Quality`, and optional `Matched`.
- **Variance Bridge & Count Proof**: Reconciles `Source Total - Target Total` down to an **Unexplained Residual of `0.00`**, paired with row-count proofs from raw inputs to matched + missing keys.
- **CSV Exports & Audit Log (`recon_audit.log`)**: Per-category CSVs plus a structured JSON log containing `run_id`, tool/Python/pandas versions, input/config/output SHA-256 hashes, stage timings, and peak memory.

---

## Automated Controls (`C1`–`C8`)

Every run evaluates eight controls returning `PASS`, `WARNING`, or `FAIL`. See [docs/controls_matrix.md](docs/controls_matrix.md) for the complete specification.

| Control | Check | Default Role | Notes |
|---|---|---|---|
| **C1** | Record Count Comparison | Advisory | Flags row-count differences |
| **C2** | Control Total Comparison | Critical | Checks `\|source_total - target_total\| <= tolerance` |
| **C3** | Null / Blank Key Check | Critical | Lists offending rows in `Data_Quality` |
| **C4** | Invalid Amount Check | Critical | Flags non-numeric amounts in `Data_Quality` |
| **C5** | Duplicate Key Check | Advisory | Exports every duplicate copy + `occurrence_count` |
| **C6** | Unmatched Record Check | Critical | Supports `max_unmatched_pct` warning band |
| **C7** | Amount Mismatch Check | Critical | Counts `TRUE_MISMATCH` only; supports `max_mismatch_pct` |
| **C8** | File Integrity (SHA-256) | Critical | Fails on empty files, identical hashes, or `--expected-source-sha256` mismatch |

---

## CLI Reference

```text
recon-checker --source <path> --target <path> --config <yaml> [options]
```

| Flag | Purpose | Default |
|---|---|---|
| `--output` | Directory for Excel, CSVs, and `recon_audit.log` | `reports/` |
| `--tolerance` | Override YAML amount tolerance | `0.01` |
| `--expected-source-sha256` | Verify source file digest under `C8` | `None` |
| `--no-matched-sheet` | Skip writing the `Matched` sheet/CSV (recommended for 1M+ rows) | `False` |
| `--format` | Output format: `xlsx`, `csv`, or `both` | `both` |
| `--log-level` | `DEBUG`, `INFO`, `WARNING`, or `ERROR` | `INFO` |

**Exit Codes:** `0` = critical controls passed (`PASS` or `WARNING`), `1` = critical control failed (`FAIL`), `2` = configuration, file I/O, or data validation error.

<details>
<summary><strong>Sample Configuration (<code>config.example.yaml</code>)</strong></summary>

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
chunk_size: 250000

# Optional WARNING bands (% of keys)
# max_unmatched_pct: 1.0
# max_mismatch_pct: 1.0

column_mappings:
  source:
    txn_id: transaction_id
    txn_date: date
  target:
    bank_ref: transaction_id
    posting_date: date

critical_controls: [C2, C3, C4, C6, C7, C8]
```

</details>

---

## Performance (1M-Row Benchmark)

Tested on `ledger_1m.csv` (999,968 rows, 35.82 MB) vs. `bank_1m.csv` (999,967 rows, 35.82 MB) with `--format both`:

| Mode | Load | Normalize | Reconcile | Controls | Report | Total | Peak Memory |
|---|---:|---:|---:|---:|---:|---:|---:|
| `--no-matched-sheet` | 2.04s | 16.69s | 4.80s | 0.001s | 0.39s | **23.93s** | 1,295 MB |
| With `Matched` sheet | 1.67s | 13.71s | 3.80s | 0.001s | 142.05s | **161.23s** | 1,493 MB |

> Core matching and controls finish in ~20–24 seconds for 2M total rows; nearly all extra time with `Matched` enabled is `openpyxl` serializing ~1M matched rows into `.xlsx` XML.

---

## Design Decisions & Limitations

- **Duplicate Attribution (`TRUE_MISMATCH` vs. `DUPLICATE_AFFECTED`)**: Duplicate keys are summed prior to the outer merge so joins stay 1-to-1 instead of exploding $N \times M$. Any resulting variance is tagged `DUPLICATE_AFFECTED` (tracked via `C5`), while `C7` counts only `TRUE_MISMATCH` rows.
- **Unparseable Amounts (`AMOUNT_UNPARSEABLE`)**: Because `NaN > tolerance` evaluates `False`, matched keys with invalid amounts on either side are explicitly tagged `AMOUNT_UNPARSEABLE` (never `MATCHED`) and exported to `Data_Quality`.
- **Input & Export Hardening**: Normalizes Excel float-like keys (`1001.0` $\rightarrow$ `1001`), parses currency symbols, accounting parentheses `(123.45)`, trailing minus `123.45-`, and `CR`/`DR` markers (`DR` = negative, `CR` = positive), sanitizes string cells starting with `=`, `+`, `-`, `@` against formula injection, and redirects exception sheets over 100,000 rows to CSV.
- **Known Limitations**: Both datasets are held in memory after chunked CSV reading (~1.3–1.5 GB peak for 2M rows), `.xlsx` inputs are best suited to moderate sizes, and the static GitHub Pages mode runs client-side in JS on `.csv` files (use the local Python CLI/server for `.xlsx` files or 1M+ rows).

---

## Testing & Project Layout

```bash
pytest -v
```

```text
Recon_checker/
├── recon_checker/          # Core engine, controls, CLI, FastAPI server & static UI
│   └── static/             # HTML/CSS/JS dashboard + client-side browser engine
├── tests/                  # Pytest suite (normalizer, engine, controls, CLI/IO, web API)
├── docs/controls_matrix.md # Detailed C1–C8 audit matrix
├── scripts/build_pages.py  # Static bundle builder for GitHub Pages
├── generate_sample_data.py # 10k sample (clean & fault-injected) + 1M benchmark generator
├── config.example.yaml     # Example YAML configuration
└── pyproject.toml          # Packaging, console scripts, ruff, mypy & pytest config
```
