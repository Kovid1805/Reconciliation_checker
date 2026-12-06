# Reconciliation Checker

**Live GitHub Pages Demo (Static Browser Mode)**: https://kovid1805.github.io/Recon_checker/

A **vectorized** financial dataset reconciliation and audit-controls engine built with Python, `pandas`, and FastAPI. Compares two datasets (e.g., an internal ledger vs. a bank statement) on composite keys, detects missing, duplicate, unparseable, and tolerance-breaching records, runs eight automated controls (`C1`–`C8`), proves a zero-residual variance bridge, and exports formatted Excel workbooks, CSVs, and SHA-256 audit logs.

---

## Documentation & Configuration
- [Controls Matrix (`C1`–`C8`)](docs/controls_matrix.md) — Default criticality (`C1`/`C5` advisory, `C2`–`C4`/`C6`–`C8` critical), `WARNING` percentage bands, and exit-code rules (`0` / `1` / `2`).
- [Example YAML Config](config.example.yaml) — Composite keys, column aliases (`column_mappings`), tolerance, `decimal_separator`/`thousands_separator`, and threshold bands.
- [Sample & Benchmark Generator](generate_sample_data.py) — Generates clean and fault-injected 10k datasets (with `injected_issues.json` manifest) plus 1M-row benchmark CSVs.

---

## Web Dashboard Preview

| Clean Reconciliation (`PASS`, Exit `0`) | Fault-Injected Exception Analysis (`FAIL`, Exit `1`) |
| --- | --- |
| ![Clean PASS Dashboard](docs/screenshots/pass_dashboard.png) | ![Exception Analysis Dashboard](docs/screenshots/exceptions_dashboard.png) |

---

## Architecture & Reconciliation Flow

1. **Chunked Ingestion & Integrity Hashing (`loader.py`, `config.py`)**: Loads `.csv` (streaming in configurable 250k-row chunks for files ≥ 20 MB with `dtype=str`) and `.xlsx` (`openpyxl`), validates YAML configuration and required columns (exit code `2` on config/data errors), computes SHA-256 file digests, and tags each row with its 1-based physical `row_number`.
2. **Vectorized Normalization & Data Quality (`normalizer.py`)**: Trims whitespace, standardizes key case, strips `.0` from Excel float-like integer keys (`1001.0` → `1001`), normalizes composite date keys to `YYYY-MM-DD`, and parses amounts across currency symbols, configurable `decimal_separator`/`thousands_separator`, accounting negatives `(123.45)`, trailing minus `123.45-`, and `CR`/`DR` markers (`DR` = negative). Null/blank keys and unparseable amounts are isolated into `Data_Quality`.
3. **Deterministic Duplicate Aggregation & Outer Merge (`engine.py`)**: Flags every copy of duplicated keys with `occurrence_count` in `Duplicates`, aggregates duplicates by summing amounts before merging (`source_dup_count`, `target_dup_count`) to prevent $N \times M$ join explosions, and runs `pd.merge(..., how="outer", indicator=True)` to classify `MISSING_IN_TARGET`, `MISSING_IN_SOURCE`, `MATCHED`, `AMOUNT_MISMATCH` (`TRUE_MISMATCH` vs. `DUPLICATE_AFFECTED`), and `AMOUNT_UNPARSEABLE`.
4. **Variance Bridge & Count Proof (`engine.py`, `report.py`)**: Proves `Source Total - Target Total = Missing in Target - Missing in Source + Net True Mismatches + Duplicate Effect + Within-Tolerance Diffs + Invalid/Null Rows` with `Unexplained Residual = 0.00`, alongside Source and Target count proofs (`raw → -null = valid → -dup excess = unique == matched + missing`).
5. **Automated Controls Gate (`controls.py`)**: Evaluates `C1`–`C8` (`C7` counts `TRUE_MISMATCH` only; `C6`/`C7` support `max_unmatched_pct`/`max_mismatch_pct` warning bands; `C8` rejects empty files, identical source/target hashes, or mismatches against `--expected-source-sha256`), returning exit code `0` on pass/advisory warnings or `1` on critical failure.
6. **Hardened Exports & Audit Trail (`report.py`, `audit_log.py`, `web.py`)**: Streams styled `.xlsx` workbooks (`Summary`, `Controls`, `Missing_in_Target`, `Missing_in_Source`, `Duplicates`, `Amount_Mismatches`, `Data_Quality`, optional `Matched`), sanitizes spreadsheet formula prefixes (`=`, `+`, `-`, `@`), redirects >100k-row exception sheets to CSV only, and logs `run_id`, versions, input/config/output SHA-256 hashes, stage timings, and peak memory to `recon_audit.log`.

---

## Pipeline Flow

```mermaid
flowchart LR
    S["Source CSV / XLSX"] --> L["loader.py<br/>SHA-256 + row_number"]
    T["Target CSV / XLSX"] --> L
    L --> N["normalizer.py<br/>Keys, Dates, Amounts"]
    N -->|Null keys & Bad amounts| DQ["Data_Quality"]
    N -->|Valid keys| D["engine.py<br/>Duplicate Agg + Outer Merge"]
    D --> EX["Missing / Duplicates / Mismatches / Unparseable"]
    D --> VB["Variance Bridge (Residual = 0.00)<br/>+ Count Proof"]
    EX --> C["controls.py<br/>C1–C8 Gate (Exit 0 / 1)"]
    VB --> C
    C --> OUT["Excel, CSVs, Audit Log & Web UI"]
```

---

## Project Layout

```text
Recon_checker/
├── recon_checker/
│   ├── __init__.py            # Package version metadata
│   ├── __main__.py            # `python -m recon_checker` entry point
│   ├── cli.py                 # CLI parser, pipeline orchestration & exit codes (0/1/2)
│   ├── config.py              # YAML parser & schema/threshold validation
│   ├── loader.py              # Streaming CSV/XLSX loader & SHA-256 hashing
│   ├── normalizer.py          # Vectorized key/date/amount normalization & Data_Quality
│   ├── engine.py              # Duplicate aggregation, outer merge & VarianceBridge
│   ├── controls.py            # C1–C8 audit controls & overall status gate
│   ├── report.py              # Streaming write-only Excel, CSVs, formula sanitization
│   ├── audit_log.py           # JSON audit logger, stage timings & peak memory
│   ├── web.py                 # FastAPI dashboard backend & download API
│   └── static/                # Interactive web UI + client-side browser engine (Pages)
├── docs/
│   ├── controls_matrix.md     # C1–C8 rules, thresholds & exit-code specification
│   └── screenshots/           # Dashboard previews (pass & exceptions)
├── scripts/
│   └── build_pages.py         # Static GitHub Pages bundle builder
├── tests/                     # 36 pytest unit, manifest, I/O, control & web API tests
├── .github/workflows/
│   ├── ci.yml                 # Matrix pytest CI (Python 3.10, 3.11, 3.12)
│   └── pages.yml              # GitHub Pages static build & deploy workflow
├── generate_sample_data.py    # 10k sample (clean & fault-injected) + 1M benchmark generator
├── config.example.yaml        # Sample composite-key & column-mapping YAML
├── pyproject.toml             # Packaging, console scripts, ruff, mypy & pytest config
└── requirements.txt           # Core & web dependencies
```

---

## How to Run

```powershell
# 1. Create virtual environment and install dependencies
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

# 2. Generate sample datasets (10k clean + fault-injected + injected_issues.json)
python generate_sample_data.py --clean

# 3. Launch the Web Dashboard UI (binds http://127.0.0.1:8000)
python -m recon_checker.web --host 127.0.0.1 --port 8000

# 4. Run CLI reconciliation on sample data
python -m recon_checker --source data/sample/ledger_sample.csv --target data/sample/bank_sample.csv --config config.example.yaml --output reports/sample --format both

# 5. Generate & run 1,000,000-row benchmark (fast mode without Matched sheet)
python generate_sample_data.py --benchmark
python -m recon_checker --source data/sample/ledger_1m.csv --target data/sample/bank_1m.csv --config config.example.yaml --output reports/benchmark_no_matched --no-matched-sheet --format both

# 6. Run full pytest suite (36 tests)
pytest -v
```

---

## Benchmark & Machine Specs

**Test Machine**:
- **CPU**: 13th Gen Intel(R) Core(TM) i5-13450HX
- **RAM**: 15.71 GB
- **OS**: Windows 10.0.26300
- **Runtime**: Python `3.12.16`, `pandas 3.1.2`

**10,000-Row Sample Run** (`9,968` source rows vs. `9,967` target rows, `--format both`):
- **Total Runtime**: **`2.88s`** | **Peak Memory**: **`95.61 MB`**

**1,000,000-Row Benchmark — Without `Matched` Sheet** (`999,968` source vs. `999,967` target, `--no-matched-sheet --format both`):
- **Total Runtime**: **`23.93s`** (`load: 2.04s`, `normalize: 16.69s`, `reconcile: 4.80s`, `controls: 0.001s`, `report: 0.39s`) | **Peak Memory**: **`1,295.37 MB`**

**1,000,000-Row Benchmark — With `Matched` Sheet** (`999,968` source vs. `999,967` target, `--format both`):
- **Total Runtime**: **`161.23s`** (`load: 1.67s`, `normalize: 13.71s`, `reconcile: 3.80s`, `controls: 0.001s`, `report: 142.05s`) | **Peak Memory**: **`1,493.45 MB`**

---

## Limitations
- **In-Memory Processing**: Datasets are materialized in memory after chunked CSV loading (~1.3–1.5 GB peak for 2M total rows); datasets beyond available RAM would require DuckDB/Polars or out-of-core partitioning.
- **Excel Serialization Throughput**: Writing ~1M matched rows to `.xlsx` XML via `openpyxl` accounts for ~88% of total runtime when `Matched` is enabled; use `--no-matched-sheet` or `--format csv` for large files.
- **Static Browser Mode Scope**: The GitHub Pages deployment runs client-side JavaScript on `.csv` files; `.xlsx` inputs, `.xlsx` downloads, and 1M-row scale require the local Python CLI or FastAPI server.
- **`CR`/`DR` Sign Convention**: Amount parsing assumes standard accounting notation (`DR` → negative, `CR` → positive).
